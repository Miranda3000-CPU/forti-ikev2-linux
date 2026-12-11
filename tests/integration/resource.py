"""Two sample dashboards, plus corporate DNS that accepts queries from VPN clients."""
import base64
import hashlib
import json
import socket
import socketserver
import ssl
import struct
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


RECORDS = {b'internal.test': '198.19.0.20', b'dashboard.internal.test': '198.19.0.21'}


def dns_answer(query, source):
    if len(query) < 17 or source not in ("10.240.0.10", "10.240.0.11"):
        return b""
    end = 12
    labels = []
    while end < len(query) and query[end]:
        size = query[end]
        labels.append(query[end + 1:end + 1 + size])
        end += 1 + size
    question_end = end + 5
    address = RECORDS.get(b".".join(labels).lower())
    answer = b""
    if address and query[end + 1:question_end] == struct.pack("!HH", 1, 1):
        answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 1, 4) + socket.inet_aton(address)
    header = struct.pack("!HHHHH", 0x8180 if address else 0x8183, 1, bool(answer), 0, 0)
    return query[:2] + header + query[12:question_end] + answer


class DnsUdp(socketserver.DatagramRequestHandler):
    def handle(self):
        self.wfile.write(dns_answer(self.rfile.read(), self.client_address[0]))


class DnsTcp(socketserver.StreamRequestHandler):
    def handle(self):
        size = self.rfile.read(2)
        if len(size) == 2:
            answer = dns_answer(self.rfile.read(int.from_bytes(size, "big")), self.client_address[0])
            self.wfile.write(len(answer).to_bytes(2, "big") + answer)


class Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "https://dashboard.internal.test:6464/login?redir=%2F")
            self.end_headers()
            return
        if self.path == "/socket" and self.headers.get("Upgrade", "").lower() == "websocket":
            key = self.headers["Sec-WebSocket-Key"]
            accept = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", base64.b64encode(accept).decode())
            self.end_headers()
            self.wfile.write(b"\x81\x05hello")
            return
        data = {"source": self.client_address[0], "host": self.headers["Host"],
                "path": self.path, "cookie": self.headers.get("Cookie", "")}
        payload = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Set-Cookie", "dashboard=integration; Path=/; Secure; HttpOnly")
        self.end_headers()
        self.wfile.write(payload)


class UdpEcho(socketserver.DatagramRequestHandler):
    def handle(self):
        if self.rfile.read() == b"who-am-i":
            self.wfile.write(self.client_address[0].encode())


internet = sys.argv[1:] == ["internet"]
router = "198.18.0.10" if internet else "198.19.0.10"
subprocess.run(["ip", "route", "replace", "10.240.0.0/24", "via", router], check=True)
if sys.argv[1:] == ["https"]:
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=dashboard.internal.test", "-keyout", "/tmp/fixture.key",
                    "-out", "/tmp/fixture.crt"], check=True, stderr=subprocess.DEVNULL)
    server = ThreadingHTTPServer(("0.0.0.0", 6464), Dashboard)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/tmp/fixture.crt", "/tmp/fixture.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
elif internet:
    udp = socketserver.UDPServer(("0.0.0.0", 53535), UdpEcho)
    threading.Thread(target=udp.serve_forever, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Dashboard)
else:
    for transport, handler in ((socketserver.UDPServer, DnsUdp), (socketserver.ThreadingTCPServer, DnsTcp)):
        dns = transport(("0.0.0.0", 53), handler)
        threading.Thread(target=dns.serve_forever, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Dashboard)
server.serve_forever()
