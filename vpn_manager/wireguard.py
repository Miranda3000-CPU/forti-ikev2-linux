"""Local WireGuard peer and portable client profile generation."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import time

from .runtime import private_write, run


def allowed_networks(gateway_ips: list[str]) -> list[str]:
    # A /0 enables a Windows firewall kill switch that also blocks Docker's
    # FortiGate transport. Partition both address families instead.
    networks = [ipaddress.IPv4Network("0.0.0.0/0")]
    excluded = [ipaddress.IPv4Network("127.0.0.0/8")]
    excluded += [ipaddress.IPv4Network(f"{ipaddress.IPv4Address(ip)}/32")
                 for ip in sorted(set(gateway_ips))]
    for exclusion in excluded:
        remaining = []
        for network in networks:
            if exclusion.subnet_of(network):
                remaining.extend(network.address_exclude(exclusion))
            elif not network.subnet_of(exclusion):
                remaining.append(network)
        networks = remaining
    return [str(item) for item in sorted(networks)] + ["::/1", "8000::/1"]


class WireGuard:
    def __init__(self, state_dir: Path, runtime_dir: Path,
                 subnet: str = "10.250.1.0/30", host_port: int = 51820,
                 runner=run):
        network = ipaddress.IPv4Network(subnet, strict=True)
        private_blocks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        if network.prefixlen != 30 or not any(
            network.subnet_of(ipaddress.IPv4Network(block)) for block in private_blocks
        ):
            raise ValueError("WG_SUBNET deve ser uma rede IPv4 privada /30.")
        self.server_ip, self.client_ip = map(str, network.hosts())
        self.network = network
        self.host_port = host_port
        if not 1 <= host_port <= 65535:
            raise ValueError("Porta WireGuard inválida.")
        self.state_dir, self.runtime_dir = state_dir, runtime_dir
        self.run = runner
        self.keys: dict[str, str] = {}

    def prepare(self) -> Path:
        path = self.state_dir / "wireguard.json"
        if path.is_symlink():
            raise ValueError("Estado WireGuard inválido.")
        if path.exists():
            try:
                os.chmod(path, 0o600)
                keys = json.loads(path.read_text())
                names = ("server_private", "server_public", "client_private", "client_public")
                if not all(len(base64.b64decode(keys[name], validate=True)) == 32 for name in names):
                    raise ValueError
                self.keys = {name: keys[name] for name in names}
            except (ValueError, TypeError, KeyError):
                raise ValueError("Chaves WireGuard persistidas inválidas.") from None
        else:
            for side in ("server", "client"):
                private = self.run(["wg", "genkey"]).stdout.strip()
                public = self.run(["wg", "pubkey"], input_text=private + "\n").stdout.strip()
                self.keys[f"{side}_private"] = private
                self.keys[f"{side}_public"] = public
            private_write(path, json.dumps(self.keys))
        config = self.runtime_dir / "wireguard.conf"
        private_write(config, (
            f"[Interface]\nPrivateKey = {self.keys['server_private']}\nListenPort = 51820\n"
            f"[Peer]\nPublicKey = {self.keys['client_public']}\n"
            f"AllowedIPs = {self.client_ip}/32, fd42:250:1::2/128\n"
        ))
        return config

    def configure(self, config: Path) -> None:
        self.run(["wg", "setconf", "wg0", str(config)])
        self.run(["ip", "address", "replace", f"{self.server_ip}/30", "dev", "wg0"])
        self.run(["ip", "link", "set", "wg0", "mtu", "1280", "up"])

    def create_kernel_interface(self) -> bool:
        return self.run(["ip", "link", "add", "wg0", "type", "wireguard"], check=False).returncode == 0

    def profile_revision(self, gateway_ips: list[str]) -> str:
        value = json.dumps([sorted(gateway_ips), str(self.network), self.host_port,
                            self.keys.get("server_public"), self.keys.get("client_public")])
        return hashlib.sha256(value.encode()).hexdigest()[:16]

    def profile(self, gateway_ips: list[str]) -> str:
        if not gateway_ips:
            raise ValueError("Conecte ao FortiGate antes de exportar o perfil.")
        routes = allowed_networks(gateway_ips)
        # An existing LAN route can be more specific than the full-tunnel
        # partitions. Route the advertised DNS server explicitly to this peer.
        dns_route = f"{self.server_ip}/32"
        if dns_route not in routes:
            routes.append(dns_route)
        return (
            "# FortiClient VPN Manager — importe no cliente WireGuard.\n"
            "# Desative este túnel para voltar à conexão comum.\n"
            f"# Revisão: {self.profile_revision(gateway_ips)}\n"
            "[Interface]\n"
            f"PrivateKey = {self.keys['client_private']}\n"
            f"Address = {self.client_ip}/32, fd42:250:1::2/128\n"
            f"DNS = {self.server_ip}\nMTU = 1280\n\n"
            "[Peer]\n"
            f"PublicKey = {self.keys['server_public']}\n"
            f"Endpoint = 127.0.0.1:{self.host_port}\n"
            f"AllowedIPs = {', '.join(routes)}\n"
            "PersistentKeepalive = 25\n"
        )

    def status(self, gateway_ips: list[str], ready: bool) -> dict:
        handshake = 0
        try:
            output = self.run(["wg", "show", "wg0", "latest-handshakes"]).stdout
            for line in output.splitlines():
                key, timestamp = line.split()
                if key == self.keys.get("client_public"):
                    handshake = int(timestamp)
        except (RuntimeError, ValueError):
            pass
        return {"enabled": True, "endpoint": f"127.0.0.1:{self.host_port}",
                "last_handshake": handshake or None,
                "active": bool(handshake and time.time() - handshake < 180),
                "profile_ready": ready,
                "profile_revision": self.profile_revision(gateway_ips) if gateway_ips else None}
