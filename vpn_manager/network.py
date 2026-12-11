"""Route sockets bound to a tunnel VIP exclusively through the XFRM interface."""

from __future__ import annotations

import ipaddress
import json

from .runtime import run


class Network:
    def __init__(self, runner=run, *, peer_ip: str | None = None, dns_ip: str | None = None):
        self.run = runner
        self.peer_ip = str(ipaddress.IPv4Address(peer_ip)) if peer_ip else None
        self.dns_ip = str(ipaddress.IPv4Address(dns_ip)) if dns_ip else None
        self.vip: str | None = None
        self.ready = False
        self._guarded_vips: set[str] = set()

    def initialize(self) -> None:
        routes = json.loads(self.run(["ip", "-j", "route", "show", "default"]).stdout)
        if not routes:
            raise RuntimeError("Container sem rota de saída.")
        self.run(["ip", "link", "add", "ipsec0", "type", "xfrm", "dev", routes[0]["dev"],
                  "if_id", "42"])
        self.run(["ip", "link", "set", "ipsec0", "mtu", "1280", "up"])
        self.run(["ip", "route", "replace", "table", "200", "default", "dev", "ipsec0"])
        self.run(["iptables", "-N", "VPN_SOURCE_GUARD"])
        self.run(["iptables", "-N", "VPN_ACTIVE"])
        self.run(["iptables", "-A", "OUTPUT", "-j", "VPN_SOURCE_GUARD"])
        self.run(["iptables", "-A", "VPN_SOURCE_GUARD", "-o", "ipsec0", "-j", "VPN_ACTIVE"])
        # The gateway negotiates IPv4 selectors. A literal IPv6 destination must
        # never reach Docker's regular uplink, even if the Docker network has IPv6.
        self.run(["ip6tables", "-A", "OUTPUT", "!", "-o", "lo", "-j", "DROP"])
        if self.peer_ip:
            self._initialize_forwarding()

    def _initialize_forwarding(self) -> None:
        # Only the authenticated host peer may forward to the IPsec interface.
        # Main-table fallbacks and inter-interface forwarding stay closed.
        self.run(["iptables", "-P", "FORWARD", "DROP"])
        self.run(["ip6tables", "-P", "FORWARD", "DROP"])
        self.run(["ip6tables", "-A", "INPUT", "-i", "wg0", "-j", "DROP"])
        for proto in ("udp", "tcp"):
            self.run(["iptables", "-A", "INPUT", "-i", "wg0", "-s", self.peer_ip,
                      "-d", self.dns_ip, "-p", proto, "--dport", "53", "-j", "ACCEPT"])
        self.run(["iptables", "-A", "INPUT", "-i", "wg0", "-j", "DROP"])
        self.run(["ip", "rule", "add", "priority", "100", "iif", "wg0", "from",
                  f"{self.peer_ip}/32", "table", "200"])
        self.run(["iptables", "-N", "WG_VPN_ACTIVE"])
        self.run(["iptables", "-A", "FORWARD", "-i", "wg0", "-o", "ipsec0",
                  "-s", self.peer_ip, "-j", "WG_VPN_ACTIVE"])
        self.run(["iptables", "-A", "FORWARD", "-i", "ipsec0", "-o", "wg0",
                  "-d", self.peer_ip, "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED",
                  "-j", "WG_VPN_ACTIVE"])
        self.run(["iptables", "-t", "mangle", "-A", "FORWARD", "-o", "ipsec0", "-p", "tcp",
                  "--tcp-flags", "SYN,RST", "SYN", "-j", "TCPMSS", "--clamp-mss-to-pmtu"])
        self.run(["iptables", "-t", "nat", "-N", "WG_VPN_SNAT"])
        self.run(["iptables", "-t", "nat", "-A", "POSTROUTING", "-o", "ipsec0",
                  "-s", self.peer_ip, "-j", "WG_VPN_SNAT"])

    def close_gate(self) -> None:
        self.ready = False
        if self.peer_ip:
            self.run(["iptables", "-F", "WG_VPN_ACTIVE"])
        self.run(["iptables", "-F", "VPN_ACTIVE"])

    def block(self) -> None:
        if self.peer_ip:
            self.run(["iptables", "-t", "nat", "-F", "WG_VPN_SNAT"])
            # conntrack preserves SNAT after rule removal. Discard this single
            # peer's mappings so a reconnect cannot keep using a previous VIP.
            self.run(["conntrack", "-D", "-s", self.peer_ip], check=False)
        if self.vip:
            self.run(["ip", "rule", "del", "priority", "101", "from", f"{self.vip}/32",
                      "table", "200"])
            self.vip = None

    def configure(self, vip: str) -> None:
        vip = str(ipaddress.IPv4Address(vip))
        if vip not in self._guarded_vips:
            # Retain previous VIP guards for sockets which outlive a rekey or
            # interface removal. Only the active VIP can pass, through ipsec0.
            self.run(["iptables", "-A", "VPN_SOURCE_GUARD", "-s", f"{vip}/32", "-j", "DROP"])
            self._guarded_vips.add(vip)
        self.run(["ip", "rule", "add", "priority", "101", "from", f"{vip}/32", "table", "200"])
        self.vip = vip
        if self.peer_ip:
            self.run(["iptables", "-t", "nat", "-A", "WG_VPN_SNAT", "-j", "SNAT",
                      "--to-source", vip])

    def open(self) -> None:
        if not self.vip:
            raise RuntimeError("VPN sem endereço virtual atribuído.")
        self.run(["iptables", "-A", "VPN_ACTIVE", "-s", f"{self.vip}/32", "-j", "ACCEPT"])
        if self.peer_ip:
            self.run(["iptables", "-A", "WG_VPN_ACTIVE", "-j", "ACCEPT"])
        self.ready = True
