"""Generate launchers for a dedicated Chromium browser using the local VPN proxy."""

import io
import shlex
import zipfile


def launcher_bundle(proxy_port: int, panel_port: int) -> bytes:
    """Return a ZIP targeting this installation's published loopback ports."""
    for port in (proxy_port, panel_port):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Porta inválida.")

    panel = f"http://127.0.0.1:{panel_port}"
    flags = (
        f"--proxy-server=http://127.0.0.1:{proxy_port}",
        f"--proxy-bypass-list=<-loopback>;{panel}",
        "--host-resolver-rules=MAP * ^NOTFOUND, EXCLUDE 127.0.0.1",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--disable-quic",
        "--ignore-certificate-errors",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        panel,
    )
    posix_args = " ".join(map(shlex.quote, flags))
    linux = """#!/bin/sh
set -eu
umask 077
profile="${XDG_DATA_HOME:-$HOME/.local/share}/FortiClientVPN/Browser-PROXY_PORT"
for app in google-chrome google-chrome-stable chromium chromium-browser; do
    if command -v "$app" >/dev/null 2>&1; then
        exec "$app" "--user-data-dir=$profile" FLAGS
    fi
done
echo 'Instale o Google Chrome ou Chromium para abrir o navegador VPN.' >&2
exit 1
"""
    macos = """#!/bin/sh
set -eu
umask 077
profile="$HOME/Library/Application Support/FortiClientVPN/Browser-PROXY_PORT"
for dir in /Applications "$HOME/Applications"; do
    for app in "Google Chrome" Chromium; do
        binary="$dir/$app.app/Contents/MacOS/$app"
        if [ -x "$binary" ]; then
            exec "$binary" "--user-data-dir=$profile" FLAGS
        fi
    done
done
echo 'Instale o Google Chrome ou Chromium para abrir o navegador VPN.' >&2
exit 1
"""
    windows = r"""@echo off
setlocal DisableDelayedExpansion
set "browser="
for %%D in ("%ProgramFiles%" "%ProgramFiles(x86)%" "%LOCALAPPDATA%") do (
    for %%A in ("Google\Chrome" "Chromium") do (
        if not defined browser if exist "%%~D\%%~A\Application\chrome.exe" set "browser=%%~D\%%~A\Application\chrome.exe"
    )
)
if not defined browser (
    echo Instale o Google Chrome ou Chromium para abrir o navegador VPN.
    pause
    exit /b 1
)
start "" "%browser%" "--user-data-dir=%LOCALAPPDATA%\FortiClientVPN\Browser-PROXY_PORT" FLAGS
"""
    # Every argument consists of fixed literals and validated integers.
    cmd_args = " ".join(f'"{arg}"' for arg in flags)
    files = {
        "Navegador-VPN-Linux.sh": (linux.replace("FLAGS", posix_args), 0o755),
        "Navegador-VPN-macOS.command": (macos.replace("FLAGS", posix_args), 0o755),
        "Navegador-VPN-Windows.cmd": (windows.replace("FLAGS", cmd_args).replace("\n", "\r\n"), 0o644),
        "LEIA-ME.txt": (f"""Conecte a VPN no painel {panel}.
No painel, abra Configurar navegador VPN e clique em Mostrar credenciais do proxy.
Extraia o ZIP e execute o arquivo do seu sistema:
  Windows: abra Navegador-VPN-Windows.cmd.
  Linux: execute sh Navegador-VPN-Linux.sh no diretório extraído.
  macOS: abra Navegador-VPN-macOS.command ou execute sh Navegador-VPN-macOS.command.

Na nova janela do Chrome/Chromium, digite a URL completa do serviço, incluindo a porta.
Quando o navegador solicitar autenticação do proxy 127.0.0.1:{proxy_port}, use as
credenciais do proxy exibidas no painel. Use as credenciais do site para entrar nele.

Sempre abra este perfil pelo lançador. O perfil ignora erros de certificado HTTPS
para todos os sites que você visitar nele. A navegação pelo perfil requer a VPN.
O navegador habitual e os demais aplicativos usam sua conexão normal.
""", 0o644),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, (contents, mode) in files.items():
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3  # Preserve executable bits on Unix when extracting.
            entry.external_attr = (0o100000 | mode) << 16
            archive.writestr(entry, contents.replace("PROXY_PORT", str(proxy_port)), zipfile.ZIP_DEFLATED)
    return buffer.getvalue()
