"""Portable host routes, persistent peer identity and confidential export."""
import base64
import configparser
import io
import ipaddress
import json
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

import pytest

from vpn_manager.manager import BusyError, Manager
from vpn_manager.wireguard import WireGuard, allowed_networks


def test_portable_routes_cover_both_families_except_loopback_and_transport():
    transport = ["198.51.100.26", "10.55.1.100", "10.55.1.100"]
    networks = [ipaddress.ip_network(item) for item in allowed_networks(transport)]
    for family, total_count in ((4, (1 << 32) - (1 << 24) - 2), (6, 1 << 128)):
        family_networks = [net for net in networks if net.version == family]
        assert all(net.prefixlen and not any(net.overlaps(prev) for prev in family_networks[:i])
                   for i, net in enumerate(family_networks))
        assert sum(n.num_addresses for n in family_networks) == total_count
    for ip in transport + ["127.32.1.2", "127.0.0.1"]:
        assert not any(ipaddress.ip_address(ip) in net for net in networks)
    for ip in ("10.64.10.1", "10.64.11.2", "9.9.9.9", "fd42:250::9", "2001:db8::1"):
        assert any(ipaddress.ip_address(ip) in net for net in networks)


def test_peer_identity_survives_recreate_and_is_only_returned_in_explicit_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("WG_ENABLED", "true")
    # Same on-disk schema used by an existing installation.
    keys = {name: base64.b64encode(bytes([i]) * 32).decode()
            for i, name in enumerate(("server_private", "client_private", "server_public", "client_public"), 1)}
    persisted = tmp_path / "wireguard.json"
    persisted.write_text(json.dumps(keys))
    m = Manager(tmp_path, tmp_path / "run", engine=Mock(), network=Mock(ready=False))
    try:
        m.wireguard.run = Mock(return_value=SimpleNamespace(stdout=""))
        m.wireguard.prepare()
        assert persisted.stat().st_mode & 0o777 == 0o600
        with pytest.raises(BusyError):
            m.wireguard_profile()
        m.network.ready = True
        m._gateway_ips = ["10.55.1.100"]
        # Profile advertises corporate DNS only after it is configured.
        with pytest.raises(BusyError):
            m.wireguard_profile()
        m._dns_servers = ["10.64.1.2"]
        config = configparser.ConfigParser()
        config.read_string(m.wireguard_profile())
        assert config["Interface"]["PrivateKey"] == keys["client_private"]
        assert config["Interface"]["DNS"] == m.wireguard.server_ip
        assert config["Peer"]["Endpoint"] == "127.0.0.1:51820"
        assert f"{m.wireguard.server_ip}/32" in config["Peer"]["AllowedIPs"].split(", ")
        assert keys["server_private"] not in m.wireguard_profile()
        assert m.status()["wireguard"]["profile_ready"]
        rev = m.wireguard_info()["profile_revision"]
        m._gateway_ips = ["10.55.1.101"]
        assert m.wireguard_info()["profile_revision"] != rev
        m.log("keys: " + keys["client_private"] + " " + keys["server_private"])
        with zipfile.ZipFile(io.BytesIO(m.diagnostics())) as archive:
            for name in archive.namelist():
                assert keys["client_private"].encode() not in archive.read(name)
                assert keys["server_private"].encode() not in archive.read(name)
    finally:
        m.close()


def test_forbids_loopback_or_multicast_peer_subnets(tmp_path):
    for subnet in ("127.1.0.0/30", "224.0.0.0/30", "10.11.0.0/24"):
        with pytest.raises(ValueError):
            WireGuard(tmp_path, tmp_path, subnet)
