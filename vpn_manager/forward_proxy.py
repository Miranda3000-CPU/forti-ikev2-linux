"""Installation credentials and tunnel-specific configuration for the HTTP proxy."""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
import secrets

from .runtime import private_write


LISTEN_PORT = 8888
USERNAME = "vpn"


def public_port() -> int:
    port = int(os.environ.get("PROXY_PORT", "8888"))
    if not 1 <= port <= 65535:
        raise ValueError("PROXY_PORT deve ser uma porta válida.")
    return port


def load_password(state_dir: Path) -> str:
    path = state_dir / "proxy-password"
    if path.is_symlink():
        raise ValueError("A credencial do proxy deve ser um arquivo privado.")
    try:
        password = path.read_text().strip()
    except FileNotFoundError:
        password = secrets.token_urlsafe(32)
        private_write(path, password + "\n")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", password):
        raise ValueError("A credencial armazenada do proxy é inválida.")
    return password


def write_config(path: Path, vip: str, password: str) -> None:
    vip = str(ipaddress.IPv4Address(vip))
    private_write(path, "\n".join([
        "nserver 127.0.0.1:53/tcp",
        "auth strong",
        f"users {USERNAME}:CL:{password}",
        f"deny * * 0.0.0.0/8,127.0.0.0/8,169.254.0.0/16,224.0.0.0/4,240.0.0.0/4,{vip},::/0",
        f"allow {USERNAME} * * * HTTP,HTTPS",
        "deny *",
        f"proxy -4 -a -p{LISTEN_PORT} -i0.0.0.0 -e{vip}",
        "",
    ]))
