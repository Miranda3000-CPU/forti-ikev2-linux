"""Regression tests for tunnel isolation, proxy access and failure cleanup."""

import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zipfile

import httpx
import pytest

from vpn_manager.config import VpnSettings
from vpn_manager.diagnostics import build_diagnostics
from vpn_manager.engine import Engine, parse_sas
from vpn_manager.gateway import create_app
from vpn_manager.manager import BusyError, Manager, parse_import
from vpn_manager.network import Network
from vpn_manager.updown import event_from_environment


def sa(vip="10.240.0.10", child=True, state="ESTABLISHED", selectors=None):
    return {"forticlient": {"state": state.encode(),
        "local-vips": [vip.encode()] if vip else [],
        "child-sas": {"forticlient-1": {"name": b"forticlient", "state": b"INSTALLED",
            "remote-ts": [item.encode() for item in (selectors or ["0.0.0.0/0"])]}} if child else {}}}


def test_connected_requires_ike_child_vip_and_same_ike_sa():
    assert parse_sas([sa()])["installed"]
    assert parse_sas([sa()])["full_tunnel"]
    assert not parse_sas([sa(child=False)])["installed"]
    assert not parse_sas([sa(state="CONNECTING")])["ike_established"]
    # Regression: don't take a VIP from an older SA that has no child.
    snapshot = parse_sas([sa(child=False), sa(vip=None)])
    assert snapshot["vip"] is None
    assert not parse_sas([{"another-profile": sa()["forticlient"]}])["installed"]


def test_split_selectors_and_complete_partition_are_distinguished():
    assert not parse_sas([sa(selectors=["10.0.0.0/8"])])["full_tunnel"]
    assert parse_sas([sa(selectors=["0.0.0.0/1", "128.0.0.0/1"])])["full_tunnel"]


def test_import_is_data_and_never_executes_shell():
    result = parse_import({"format": "env", "content": '''# comment
VPN_GATEWAY=vpn.example.org
VPN_PASSWORD='$(touch /tmp/should-not-exist) $HOME'
VPN_PSK="spaced key"''', })
    assert result["VPN_PASSWORD"] == "$(touch /tmp/should-not-exist) $HOME"
    assert result["VPN_PSK"] == "spaced key"
    for value in ("source secrets.sh", "INVALID=hello", 'VPN_PSK="unterminated'):
        with pytest.raises(ValueError):
            parse_import({"format": "env", "content": value})
    with pytest.raises(ValueError):
        parse_import({"format": "json", "content": "[]"})


def test_updown_only_records_ipv4_attributes():
    event = event_from_environment({"PLUTO_CONNECTION": "forticlient", "PLUTO_VERB": "up-host",
        "PLUTO_MY_SOURCEIP4_1": "10.240.0.10", "PLUTO_DNS4_1": "10.0.0.53",
        "PLUTO_DNS4_2": "not-an-ip", "VPN_PASSWORD": "must-not-be-copied"})
    assert event["dns"] == ["10.0.0.53"]
    assert "must-not-be-copied" not in json.dumps(event)


def test_inflight_sockets_can_only_leave_on_xfrm_with_the_current_vip():
    commands = []
    def runner(argv, **kwargs):
        commands.append(argv)
        return SimpleNamespace(stdout='[{"dev":"eth0"}]')
    network = Network(runner)
    network.initialize()
    for vip in ("10.240.0.10", "10.240.0.11"):
        network.configure(vip)
        network.open()
        assert network.ready
        network.close_gate()
        network.block()
        assert not network.ready
        guard = ["iptables", "-A", "VPN_SOURCE_GUARD", "-s", f"{vip}/32", "-j", "DROP"]
        enable = ["iptables", "-A", "VPN_ACTIVE", "-s", f"{vip}/32", "-j", "ACCEPT"]
        assert commands.index(guard) < commands.index(enable)
        assert ["iptables", "-F", "VPN_ACTIVE"] in commands[commands.index(enable)+1:]
    assert ["iptables", "-A", "OUTPUT", "-j", "VPN_SOURCE_GUARD"] in commands
    assert ["iptables", "-A", "VPN_SOURCE_GUARD", "-o", "ipsec0", "-j", "VPN_ACTIVE"] in commands
    assert not any("VPN_SOURCE_GUARD" in command and "-F" in command for command in commands)


@pytest.fixture
def manager(tmp_path):
    engine = Mock(spec=Engine)
    engine.snapshot.return_value = parse_sas([])
    network = Mock()
    network.ready = False
    controller = Manager(tmp_path, tmp_path / "runtime", engine=engine, network=network)
    yield controller
    controller.close()


def test_config_changes_rejected_while_queued_or_connected(manager):
    manager._busy = True
    with pytest.raises(BusyError):
        manager.update_config({"user": "racing-edit"})
    manager._busy = False
    manager._desired_connected = True
    with pytest.raises(BusyError):
        manager.clear_config()


def test_http_metadata_can_be_updated_without_interrupting_connected_vpn(manager):
    manager._desired_connected = True
    manager._snapshot = parse_sas([sa()])
    public = manager.update_config({"fortios_url": "https://10.64.10.1:6464/login?redir=%2F", "http_verify_tls": False})
    assert not public["http_verify_tls"]
    assert public["fortios_url"].endswith("redir=%2F")
    manager.engine.terminate.assert_not_called()
    with pytest.raises(BusyError):
        manager.update_config({"gateway": "198.18.0.11"})


def test_proxy_password_persists_and_stays_out_of_status_and_diagnostics(manager, tmp_path):
    password = manager.proxy_credentials()["password"]
    assert (tmp_path / "proxy-password").stat().st_mode & 0o777 == 0o600
    after_restart = Manager(tmp_path, engine=Mock(), network=Mock())
    try:
        assert after_restart.proxy_credentials() == manager.proxy_credentials()
    finally:
        after_restart.close()
    assert password not in json.dumps(manager.status())
    manager.log(f"test {password}")
    assert password not in manager.logs_snapshot()[-1]
    with zipfile.ZipFile(io.BytesIO(manager.diagnostics())) as archive:
        for filename in archive.namelist():
            assert password.encode() not in archive.read(filename)


def test_failure_unloads_credentials_terminates_sa_and_does_not_fake_success(manager):
    manager.store.update({"gateway": "198.18.0.10", "user": "u", "password": "hidden-pass", "psk": "hidden-psk"})
    manager.engine.initiate.side_effect = RuntimeError("hidden-pass hidden-psk")
    manager.jobs["j"] = {}
    manager._execute("j", "connect", {})
    assert manager.jobs["j"]["state"] == "failed"
    assert not manager._desired_connected
    assert not manager._snapshot["installed"]
    manager.engine.unload.assert_called_once()
    assert manager.engine.terminate.call_count >= 1
    assert "hidden-pass" not in json.dumps(manager.jobs)
    assert "hidden-psk" not in "\n".join(manager.lines)


def test_proxy_and_dns_are_stopped_before_removing_vip_route(manager):
    order = []
    manager.network.close_gate.side_effect = lambda: order.append("drop")
    manager._processes.update(proxy="proxy", dns="dns")
    manager._stop_process = order.append
    manager.network.block.side_effect = lambda: order.append("remove-vip-route")
    manager._block()
    assert order == ["drop", "proxy", "dns", "remove-vip-route"]


def test_no_dns_still_permits_ip_only_and_never_uses_docker_resolver(manager):
    manager._desired_connected = True
    manager.engine.snapshot.return_value = parse_sas([sa()])
    manager._received_dns = lambda vip: []
    manager._start_listener = Mock()
    assert manager._refresh_network()
    assert manager._start_listener.call_count == 2
    dns = (manager.runtime_dir / "dnsmasq.conf").read_text().splitlines()
    assert "no-resolv" in dns and "no-hosts" in dns
    assert not any(line.startswith("server=") for line in dns)
    manager.network.open.assert_called_once()


def test_narrowed_selectors_keep_proxy_closed(manager):
    manager._desired_connected = True
    manager.engine.snapshot.return_value = parse_sas([sa(selectors=["10.0.0.0/8"])])
    manager._start_listener = Mock()
    assert not manager._refresh_network()
    manager._start_listener.assert_not_called()
    assert "restringiu" in manager._error


def test_rekey_replaces_proxy_source_address_and_dns_forwarding(manager):
    manager._desired_connected = True
    manager._received_dns = lambda vip: ["10.0.42.53"]
    manager._start_listener = Mock()
    for vip in ("10.240.0.10", "10.240.0.11"):
        manager.engine.snapshot.return_value = parse_sas([sa(vip=vip)])
        assert manager._refresh_network()
        proxy = (manager.runtime_dir / "3proxy.cfg").read_text().splitlines()
        assert f"server=10.0.42.53@{vip}" in (manager.runtime_dir / "dnsmasq.conf").read_text()
        assert "nserver 127.0.0.1:53/tcp" in proxy
        assert f"proxy -4 -a -p8888 -i0.0.0.0 -e{vip}" in proxy
    assert manager._start_listener.call_count == 4


def test_dns_received_by_resolve_plugin_is_used_when_updown_has_no_attributes(manager, tmp_path):
    manager.runtime_dir = tmp_path
    (tmp_path / "tunnel-event.json").write_text(json.dumps({
        "verb": "up-host", "vip": "10.240.0.10", "dns": []}))
    (tmp_path / "resolv.conf").write_text("# private plugin file\nnameserver 198.19.0.20\n")
    assert manager._received_dns("10.240.0.10") == ["198.19.0.20"]


def test_shutdown_cannot_start_process_or_reopen_forwarding(manager):
    manager._stopping.set()
    with pytest.raises(RuntimeError, match="encerramento"):
        manager._spawn("dns", ["must-not-run"])
    assert not manager._refresh_network()
    manager.network.open.assert_not_called()


def test_monitor_retries_child_loss_even_when_ike_is_established(manager):
    with patch.object(manager._stopping, "wait", side_effect=[False, True]):
        manager._desired_connected = True
        manager._snapshot = parse_sas([sa(child=False)])
        manager._refresh_network = Mock(return_value=False)
        manager._monitor()
    manager.engine.initiate.assert_called_once_with(timeout=15)


def test_exhausted_recovery_is_an_explicit_error(manager):
    with patch.object(manager._stopping, "wait", side_effect=[False, True]):
        manager._desired_connected = True
        manager._retry_count = 3
        manager._refresh_network = Mock(return_value=False)
        manager._monitor()
    assert manager._state == "error"
    assert "três tentativas" in manager._error


def test_diagnostics_never_include_credentials():
    body = build_diagnostics({"user": "example"}, {"error": "password abc123"},
                             ["PSK = xyz123", "PrivateKey = abc123", "hello abc123 xyz123"],
                             ["abc123", "xyz123"])
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        for name in archive.namelist():
            text = archive.read(name).decode()
            assert "abc123" not in text and "xyz123" not in text


def test_gateway_liveness_is_separate_from_tunnel_readiness(manager):
    async def verify():
        app = create_app(manager, start_runtime=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
            assert (await client.get("/healthz")).status_code == 200
            assert (await client.get("/readyz")).status_code == 503
            assert not (await client.get("/status")).json()["connected"]
            response = await client.put("/config", json={"password": "must-stay-secret"})
            assert response.status_code == 200
            assert "must-stay-secret" not in response.text
            proxy = await client.get("/browser-access")
            assert proxy.json() == {"enabled": True, "host": "127.0.0.1", "port": 8888, "ready": False}
            credentials = await client.get("/browser-access/credentials")
            assert credentials.json() == manager.proxy_credentials()
            assert credentials.headers["Cache-Control"] == "no-store"
            response = await client.put("/config", json={"password": "bad\nsecret"})
            assert response.status_code == 422
            assert "bad" not in response.text
    asyncio.run(verify())
