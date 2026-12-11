"""Disposable IKEv2 PSK/EAP responder. Test credentials only, no host services."""
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


ROOT = Path("/run/integration")
ROOT.mkdir(mode=0o700, exist_ok=True)
os.umask(0o077)
ENV = dict(os.environ, STRONGSWAN_CONF=str(ROOT / "strongswan.conf"))
CHARON = None
VIP = "10.240.0.10"
LOCK = threading.Lock()


def stop():
    global CHARON
    if CHARON is not None:
        CHARON.terminate()
        try:
            CHARON.wait(timeout=10)
        except subprocess.TimeoutExpired:
            CHARON.kill()
            CHARON.wait(timeout=5)
        CHARON = None


def start():
    global CHARON
    (ROOT / "strongswan.conf").write_text("""
charon {
    load_modular = no
    load = aes sha1 sha2 md5 hmac kdf random nonce x509 pubkey pkcs1 pem openssl kernel-netlink socket-default vici eap-identity eap-mschapv2
    install_routes = yes
    filelog { stdout { path = /dev/stdout; default = 1; flush_line = yes; } }
    plugins { vici { socket = unix:///run/charon.vici } }
}
""".replace(";", "\n"))
    (ROOT / "swanctl.conf").write_text("""
connections {
    integration {
        version = 2
        local_addrs = 198.18.0.10
        remote_addrs = %any
        proposals = aes256-sha256-modp2048
        pools = clients
        local { auth = psk; id = vpn.integration; }
        remote { auth = eap-mschapv2; eap_id = %any; }
        children {
            integration {
                local_ts = 0.0.0.0/0
                remote_ts = dynamic
                esp_proposals = aes256-sha256-modp2048,aes256-sha256
                dpd_action = clear
            }
        }
    }
}
pools {
    clients {
        addrs = VIP_PLACEHOLDER
        dns = 198.19.0.20
    }
}
secrets {
    ike-integration { secret = integration-psk; }
    eap-integration { id = integration-user; secret = integration-password; }
}
""".replace("VIP_PLACEHOLDER", VIP).replace(";", "\n"))
    CHARON = subprocess.Popen(["/usr/lib/ipsec/charon"], env=ENV)
    deadline = time.monotonic() + 15
    while not Path("/run/charon.vici").is_socket():
        if CHARON.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError("Responder charon failed to start")
        time.sleep(0.1)
    subprocess.run(["swanctl", "--load-all", "--file", str(ROOT / "swanctl.conf")], env=ENV, check=True)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        payload = json.dumps({"up": CHARON is not None and CHARON.poll() is None, "vip": VIP}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        global VIP
        with LOCK:
            if self.path == "/down":
                stop()
            elif self.path == "/up":
                stop()
                start()
            elif self.path == "/new-vip":
                stop()
                VIP = "10.240.0.11"
                start()
            elif self.path == "/reset":
                stop()
                VIP = "10.240.0.10"
                start()
            else:
                self.send_error(404)
                return
        self.do_GET()


def shutdown(*_):
    stop()
    raise SystemExit(0)


signal.signal(signal.SIGTERM, shutdown)
signal.signal(signal.SIGINT, shutdown)
start()
ThreadingHTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
