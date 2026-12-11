"""Capture assigned VIP/DNS attributes without changing the host resolver."""

import ipaddress
import json
import os
from pathlib import Path
import time

from .runtime import private_write


def event_from_environment(environment) -> dict:
    dns = []
    for key, value in environment.items():
        if key.startswith("PLUTO_DNS4_"):
            try:
                dns.append(str(ipaddress.IPv4Address(value)))
            except ValueError:
                continue
    return {"verb": environment.get("PLUTO_VERB", ""),
            "connection": environment.get("PLUTO_CONNECTION", ""),
            "vip": environment.get("PLUTO_MY_SOURCEIP4_1", ""),
            "dns": list(dict.fromkeys(dns)), "time": time.time()}


def main():
    event = event_from_environment(os.environ)
    if event["connection"] == "forticlient":
        private_write(Path("/run/vpn-manager/tunnel-event.json"), json.dumps(event))


if __name__ == "__main__":
    main()
