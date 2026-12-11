"""Control strongSwan through its native VICI protocol, never host services."""

from __future__ import annotations

from contextlib import contextmanager
import ipaddress
import socket

import vici

from .config import VpnSettings, build_connection


def decode(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {decode(key): decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode(item) for item in value]
    return value


def parse_sas(events: list[dict], name: str = "forticlient") -> dict:
    result = {"installed": False, "ike_established": False, "vip": None,
              "remote_ts": [], "full_tunnel": False}
    for event in decode(events):
        sa = event.get(name)
        if not sa or sa.get("state") != "ESTABLISHED":
            continue
        # VIP and CHILD_SA must belong to this exact IKE_SA. Never combine
        # attributes from an older/rekeying SA with a second one.
        result = {"installed": False, "ike_established": False, "vip": None,
                  "remote_ts": [], "full_tunnel": False}
        result["ike_established"] = True
        for vip in sa.get("local-vips", []):
            try:
                address = ipaddress.IPv4Address(vip)
                if not address.is_unspecified:
                    result["vip"] = str(address)
                    break
            except ValueError:
                continue
        selectors = []
        for child in sa.get("child-sas", {}).values():
            if child.get("name") == name and child.get("state") == "INSTALLED":
                result["installed"] = True
                selectors.extend(child.get("remote-ts", []))
        try:
            networks = list(ipaddress.collapse_addresses([
                ipaddress.IPv4Network(item, strict=False) for item in selectors
            ]))
            result["remote_ts"] = [str(item) for item in networks]
            result["full_tunnel"] = networks == [ipaddress.IPv4Network("0.0.0.0/0")]
        except ValueError:
            result["full_tunnel"] = False
        if result["installed"] and result["vip"]:
            return result
    return result


class Engine:
    def __init__(self, socket_path: str = "/run/charon.vici", log=lambda message: None):
        self.socket_path = socket_path
        self.log = log

    @contextmanager
    def session(self, timeout=15):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(self.socket_path)
            yield vici.Session(connection)

    def alive(self) -> bool:
        try:
            with self.session() as session:
                session.version()
            return True
        except (OSError, vici.exception.SessionException):
            return False

    def load(self, settings: VpnSettings, gateway: str, name="forticlient") -> None:
        with self.session() as session:
            session.load_shared({"id": f"{name}-psk", "type": "IKE",
                                 "data": settings.psk.encode(), "owners": [settings.remote_id]})
            session.load_shared({"id": f"{name}-eap", "type": "EAP",
                                 "data": settings.password.encode(),
                                 "owners": [settings.eap_identity or settings.user]})
            session.load_conn(build_connection(settings, gateway, name))

    def initiate(self, name="forticlient", timeout=90) -> list[str]:
        logs = []
        with self.session(timeout + 10) as session:
            try:
                for event in session.initiate({"child": name, "timeout": str(timeout * 1000),
                                               "init-limits": "yes", "loglevel": "1"}):
                    message = decode(event).get("msg", "")
                    logs.append(message)
                    self.log(message)
            except vici.exception.CommandException as exc:
                # Caller maps the error without returning raw protocol data.
                exc.vpn_logs = logs
                raise
        return logs

    def terminate(self, name="forticlient") -> None:
        with self.session(20) as session:
            try:
                list(session.terminate({"ike": name, "timeout": "10000", "force": "yes"}))
            except vici.exception.CommandException as exc:
                if "no matching" not in str(exc).lower():
                    raise

    def unload(self, name="forticlient") -> None:
        with self.session() as session:
            try:
                session.unload_conn({"name": name})
            except vici.exception.CommandException as exc:
                if "not found" not in str(exc).lower() and "not loaded" not in str(exc).lower():
                    raise
            for identifier in (f"{name}-eap", f"{name}-psk"):
                try:
                    session.unload_shared({"id": identifier})
                except vici.exception.CommandException as exc:
                    if "not found" not in str(exc).lower() and "not loaded" not in str(exc).lower():
                        raise

    def snapshot(self) -> dict:
        with self.session() as session:
            return parse_sas(list(session.list_sas({"ike": "forticlient"})))

    def reload(self) -> None:
        with self.session() as session:
            session.reload_settings()
