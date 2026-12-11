"""Exercise the browser's HTTP proxy and CONNECT paths through a disposable IKEv2 VPN."""
import base64
import os
import socket
import ssl
import time

import httpx

import host_peer


API = httpx.Client(transport=httpx.HTTPTransport(uds=os.environ["CONTROL_SOCKET"]),
                   base_url="http://gateway", timeout=5, trust_env=False)
DIRECT = httpx.Client(trust_env=False, timeout=3)
PROXY = "http://198.18.0.20:8888"
SERVER = "http://198.18.0.10:8081"
FIRST = "http://198.19.0.20:8080"
SECOND = "https://dashboard.internal.test:6464"


def wait_for(fn, label, timeout=45):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = fn()
            if last:
                return last
        except (OSError, httpx.HTTPError, AssertionError) as exc:
            last = str(exc)
        time.sleep(0.5)
    raise AssertionError(f"Timeout: {label}: {last}")


def action(name):
    response = API.post(f"/actions/{name}", json={})
    response.raise_for_status()
    job_id = response.json()["id"]

    def completed():
        job = API.get(f"/jobs/{job_id}").json()
        if job["state"] == "failed":
            raise RuntimeError(f"{name} failed: {job}")
        return job if job["state"] == "succeeded" else None

    return wait_for(completed, f"job {name}", timeout=120)


def verify_data(browser, vip):
    page = browser.get(FIRST + "/redirect", follow_redirects=True)
    assert [item.status_code for item in page.history] == [302]
    assert page.status_code == 200
    assert page.json()["path"] == "/login?redir=%2F" and page.json()["source"] == vip, page.text
    assert page.json()["host"] == "dashboard.internal.test:6464", page.text
    asset = browser.get(SECOND + "/main.js")
    assert asset.status_code == 200 and "dashboard=integration" in asset.json()["cookie"]
    first = browser.get(FIRST)
    assert first.status_code == 200 and first.json()["source"] == vip, first.text
    return True


def verify_websocket(username, password):
    authorization = base64.b64encode(f"{username}:{password}".encode()).decode()
    destination = "dashboard.internal.test:6464"
    with socket.create_connection(("198.18.0.20", 8888), timeout=5) as client:
        client.sendall((f"CONNECT {destination} HTTP/1.1\r\nHost: {destination}\r\n"
                        f"Proxy-Authorization: Basic {authorization}\r\n\r\n").encode())
        with client.makefile("rb") as response:
            assert response.readline().split()[1] == b"200"
            while response.readline() not in (b"\r\n", b""):
                pass
        context = ssl._create_unverified_context()  # self-signed test dashboard
        with context.wrap_socket(client, server_hostname="dashboard.internal.test") as tls:
            key = base64.b64encode(os.urandom(16)).decode()
            tls.sendall((f"GET /socket HTTP/1.1\r\nHost: {destination}\r\nUpgrade: websocket\r\n"
                         f"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n").encode())
            with tls.makefile("rb") as upgraded:
                assert upgraded.readline().split()[1] == b"101"
                while upgraded.readline() not in (b"\r\n", b""):
                    pass
                assert upgraded.read(7) == b"\x81\x05hello"


def require_unreachable(browser, url):
    try:
        response = browser.get(url)
    except httpx.HTTPError:
        return
    assert response.status_code >= 400, f"Unexpected access to {url} ({response.status_code})"


DIRECT.post(SERVER + "/reset", timeout=15).raise_for_status()
action("disconnect")
API.put("/config", json={
    "gateway": "198.18.0.10", "user": "integration-user", "password": "integration-password",
    "psk": "integration-psk", "save_credentials": False, "crypto_profile": "standard",
    "virtual_ip": "0.0.0.0", "dns_servers": [], "fortios_url": "http://internal.test:8080/",
}).raise_for_status()
action("connect")
status = API.get("/status").json()
assert status["connected"] and status["vip"] == "10.240.0.10", status
assert status["dns_servers"] == ["198.19.0.20"], status
secret = API.get("/browser-access/credentials")
secret.raise_for_status()
auth = secret.json()["username"], secret.json()["password"]

profile = API.get("/wireguard/profile")
profile.raise_for_status()
assert status["wireguard"]["enabled"] and status["wireguard"]["profile_ready"]
assert DIRECT.get(host_peer.PUBLIC_URL).json()["source"] == "198.18.0.30"

for invalid in (None, ("integration", "invalid")):
    with httpx.Client(proxy=httpx.Proxy(PROXY, auth=invalid), trust_env=False, timeout=5) as client:
        assert client.get(FIRST).status_code == 407
print("PASS: proxy credentials are required", flush=True)
with host_peer.connected_profile(profile.text), httpx.Client(
    proxy=httpx.Proxy(PROXY, auth=auth), trust_env=False, verify=False, timeout=5,
) as browser:
    wait_for(lambda: host_peer.verify_host("10.240.0.10"), "host traffic and DNS via WireGuard")
    assert API.get("/status").json()["wireguard"]["active"]
    print("PASS: workstation TCP/UDP, corporate DNS and simulated internet use the VPN VIP", flush=True)
    wait_for(lambda: verify_data(browser, "10.240.0.10"), "two dashboards via IP and corporate DNS")
    verify_websocket(*auth)
    print("PASS: IP, DNS, HTTP redirect, self-signed HTTPS, cookies and WSS via negotiated VIP", flush=True)
    assert action("http-test")["result"]["status_code"] == 200
    action("disconnect")
    for url in (FIRST, SECOND, SERVER):
        require_unreachable(browser, url)
    host_peer.verify_blocked()
    DIRECT.get(SERVER).raise_for_status()
    print("PASS: disconnect blocks proxy requests and preserves ordinary direct connectivity", flush=True)
    DIRECT.post(SERVER + "/new-vip", timeout=15).raise_for_status()
    action("connect")
    wait_for(lambda: verify_data(browser, "10.240.0.11"), "reconnect with new VIP")
    wait_for(lambda: host_peer.verify_host("10.240.0.11"), "workstation reconnect with new VIP")
    print("PASS: proxy and workstation recover on the new IKEv2 VIP", flush=True)
    DIRECT.post(SERVER + "/down", timeout=15).raise_for_status()
    wait_for(lambda: not API.get("/status").json()["connected"], "responder outage", timeout=60)
    for url in (FIRST, SECOND, SERVER):
        require_unreachable(browser, url)
    host_peer.verify_blocked()
    print("PASS: loss of the upstream VPN blocks direct fallback for proxy and workstation", flush=True)
    action("disconnect")

assert DIRECT.get(host_peer.PUBLIC_URL).json()["source"] == "198.18.0.30"
print("PASS: deactivating the local profile restores ordinary networking", flush=True)
