"""A workstation namespace using the profile exported by the real gateway."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory

import httpx


PUBLIC_HOST = "198.18.0.25"
PUBLIC_URL = f"http://{PUBLIC_HOST}:8080/"
DASHBOARD = "https://dashboard.internal.test:6464/"
GATEWAY = "198.18.0.20"
RESPONDER = "198.18.0.10"
INTERFACE = "hostwg"


def route_device(address):
    result = subprocess.check_output(["ip", "-j", "route", "get", address], text=True)
    return json.loads(result)[0]["dev"]


@contextmanager
def connected_profile(profile):
    # The workstation is another container. Only the loopback transport endpoint
    # differs from a workstation running Docker; use the bridge address here.
    endpoint = "Endpoint = 127.0.0.1:51820"
    assert endpoint in profile
    dns = next(line.removeprefix("DNS = ") for line in profile.splitlines() if line.startswith("DNS = "))
    physical = route_device(GATEWAY)
    subprocess.run(["ip", "route", "add", GATEWAY + "/32", "dev", physical], check=True)
    resolver = Path("/etc/resolv.conf")
    saved_resolver = resolver.read_bytes()
    with TemporaryDirectory() as directory:
        conf = Path(directory) / f"{INTERFACE}.conf"
        # This namespace has no desktop DNS service. Apply the exact DNS value
        # from the profile to its resolver and leave all route setup to wg-quick.
        lines = [line.replace(endpoint, "Endpoint = " + GATEWAY + ":51820")
                 for line in profile.splitlines() if not line.startswith("DNS = ")]
        conf.touch(mode=0o600)
        conf.write_text("\n".join(lines) + "\n")
        env = dict(os.environ, WG_I_PREFER_BUGGY_USERSPACE_TO_POLISHED_KMOD="1")
        subprocess.run(["wg-quick", "up", str(conf)], check=True, env=env)
        try:
            resolver.write_text(f"nameserver {dns}\noptions timeout:1 attempts:1\n")
            for dest in (PUBLIC_HOST, "203.0.113.77", "198.19.0.20", "2001:db8::5", dns):
                assert route_device(dest) == INTERFACE, dest
            assert route_device("127.0.0.1") == "lo"
            assert route_device(RESPONDER) == physical
            yield
        finally:
            resolver.write_bytes(saved_resolver)
            subprocess.run(["wg-quick", "down", str(conf)], check=True, env=env)
            subprocess.run(["ip", "route", "del", GATEWAY + "/32", "dev", physical], check=True)


def external_udp():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(1.5)
        client.sendto(b"who-am-i", (PUBLIC_HOST, 53535))
        return client.recv(256).decode()


def verify_host(vip):
    with httpx.Client(trust_env=False, verify=False, timeout=4) as app:
        for url in (PUBLIC_URL, "http://198.19.0.20:8080/", DASHBOARD):
            result = app.get(url)
            assert result.status_code == 200 and result.json()["source"] == vip, url
    assert external_udp() == vip
    assert socket.gethostbyname("dashboard.internal.test") == "198.19.0.21"
    return True


def verify_blocked():
    for url in (PUBLIC_URL, "http://198.19.0.20:8080/"):
        try:
            httpx.get(url, trust_env=False, timeout=1.5)
        except httpx.TransportError:
            pass
        else:
            raise AssertionError(f"A workstation request escaped to {url}")
    try:
        external_udp()
    except OSError:
        pass
    else:
        raise AssertionError("A workstation UDP packet escaped")
    try:
        socket.gethostbyname("dashboard.internal.test")
    except socket.gaierror:
        pass
    else:
        raise AssertionError("DNS remained reachable with the tunnel down")
