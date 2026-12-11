"""Single VPN lifecycle owner and serialized asynchronous user operations."""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import copy
import ipaddress
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import threading
import time
import uuid
from pydantic import ValidationError

from .config import ConfigStore, VpnSettings
from .diagnostics import build_diagnostics
from .engine import Engine
from .network import Network
from .profiles import PROBE_CANDIDATES, map_engine_error, scrub_secrets
from .runtime import private_write
from .tunnel_http import test_http
from .wireguard import WireGuard
from . import forward_proxy


class BusyError(RuntimeError):
    pass


def parse_import(payload: dict) -> dict:
    content = payload.get("content")
    if not isinstance(content, str) or len(content.encode()) > 65536:
        raise ValueError("Forneça um arquivo JSON ou .env de até 64 KiB.")
    if payload.get("format") == "json":
        result = json.loads(content)
        if not isinstance(result, dict):
            raise ValueError("A configuração importada deve ser um objeto JSON.")
        return result
    if payload.get("format") != "env":
        raise ValueError("Formato de importação não suportado.")
    result = {}
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:]
        name, separator, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if not separator or not name.startswith("VPN_") or not name.replace("_", "").isalnum():
            raise ValueError("Arquivo .env inválido; importe somente variáveis VPN_*." )
        if value.startswith(('"', "'")):
            quote = value[0]
            if len(value) < 2 or value[-1] != quote:
                raise ValueError("Valor entre aspas inválido no arquivo .env.")
            value = value[1:-1]
            if quote == '"':
                value = value.replace('\\"', '"').replace('\\\\', '\\')
        else:
            value = value.split(" #", 1)[0].rstrip()
        # Dollar signs and shell syntax are literal data. No source/eval/expansion.
        result[name] = value
    return result


class Manager:
    def __init__(self, state_dir: Path, runtime_dir: Path = Path("/run/vpn-manager"),
                 engine=None, network=None):
        self.state_dir, self.runtime_dir = state_dir, runtime_dir
        self.store = ConfigStore(state_dir / "config.json")
        self.store.load()
        self.lock = threading.RLock()
        self.operation_lock = threading.Lock()
        self.lines = deque(maxlen=1000)
        self.jobs: dict[str, dict] = {}
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vpn-operation")
        self._stopping = threading.Event()
        self._processes: dict[str, subprocess.Popen] = {}
        self._busy = False
        self._desired_connected = False
        self._state = "disconnected"
        self._error = ""
        self._fatal = False
        self._gateway_name = ""
        self._gateway_ips: list[str] = []
        self._snapshot = {"installed": False, "ike_established": False, "vip": None,
                          "remote_ts": [], "full_tunnel": False}
        self._dns_servers: list[str] = []
        self._active_network = None
        self._last_attempt = 0.0
        self._retry_count = 0
        self._proxy_port = forward_proxy.public_port()
        self._proxy_password = forward_proxy.load_password(state_dir)
        self.wireguard = None
        if os.environ.get("WG_ENABLED", "false").lower() == "true":
            self.wireguard = WireGuard(state_dir, runtime_dir, os.environ.get("WG_SUBNET", "10.250.1.0/30"),
                                       int(os.environ.get("WG_HOST_PORT", "51820")))
        self.network = network or Network(peer_ip=self.wireguard.client_ip if self.wireguard else None,
                                          dns_ip=self.wireguard.server_ip if self.wireguard else None)
        self.engine = engine or Engine(log=self.log)

    def known_secrets(self) -> list[str]:
        settings = self.store.get()
        keys = self.wireguard.keys if self.wireguard else {}
        return [settings.password, settings.psk, self._proxy_password,
                keys.get("client_private", ""), keys.get("server_private", "")]

    def wireguard_info(self) -> dict:
        with self.lock:
            if not self.wireguard:
                return {"enabled": False, "endpoint": None, "profile_ready": False,
                        "active": False, "last_handshake": None, "profile_revision": None}
            return self.wireguard.status(self._gateway_ips, self._wireguard_profile_ready())

    def _wireguard_profile_ready(self) -> bool:
        return bool(self.wireguard and self.wireguard.keys and self._gateway_ips
                    and self.network.ready and self._dns_servers)

    def wireguard_profile(self) -> str:
        with self.lock:
            if not self._wireguard_profile_ready():
                raise BusyError("O perfil requer WireGuard habilitado e a VPN conectada com DNS corporativo.")
            return self.wireguard.profile(self._gateway_ips)

    def proxy_info(self) -> dict:
        with self.lock:
            process = self._processes.get("proxy")
            return {"enabled": True, "host": "127.0.0.1", "port": self._proxy_port,
                    "ready": bool(self.network.ready and process and process.poll() is None)}

    def proxy_credentials(self) -> dict:
        return {"username": forward_proxy.USERNAME, "password": self._proxy_password}

    def log(self, message: str) -> None:
        clean = scrub_secrets(str(message), self.known_secrets())
        line = time.strftime("%H:%M:%S") + " " + clean
        with self.lock:
            self.lines.append(line)
        print(line, flush=True)

    def _spawn(self, name: str, argv: list[str], env=None):
        with self.lock:
            if self._stopping.is_set():
                raise RuntimeError("Serviço em encerramento.")
            process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, bufsize=1, env=env)
            self._processes[name] = process
        def capture():
            for line in process.stdout:
                self.log(f"{name}: {line.rstrip()}")
        threading.Thread(target=capture, daemon=True, name=f"log-{name}").start()
        return process

    def _write_charon_settings(self, settings: VpnSettings):
        private_write(self.runtime_dir / "charon-settings.conf", (
            "charon {\n"
            f" keep_alive = {settings.nat_keepalive}s\n"
            " filelog { stdout {\n"
            f"  default = {settings.charon_loglevel}\n"
            "  ike_name = yes\n  flush_line = yes\n } }\n}\n"
        ))

    def start(self) -> None:
        self.runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._write_charon_settings(self.store.get())
        private_write(self.runtime_dir / "resolv.conf", "")
        if self.wireguard:
            config = self.wireguard.prepare()
            if not self.wireguard.create_kernel_interface():
                env = dict(os.environ, WG_I_PREFER_BUGGY_USERSPACE_TO_POLISHED_KMOD="1")
                process = self._spawn("wireguard", ["wireguard-go", "-f", "wg0"], env)
                deadline = time.monotonic() + 10
                while not Path("/run/wireguard/wg0.sock").is_socket():
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("O dispositivo WireGuard não iniciou no container.")
                    time.sleep(0.05)
        self.network.initialize()
        if self.wireguard:
            self.wireguard.configure(config)
        self._spawn("charon", ["/usr/lib/ipsec/charon"])
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if any(process.poll() is not None for process in self._processes.values()):
                raise RuntimeError("Um processo de rede encerrou durante a inicialização.")
            if self.engine.alive():
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("O motor VPN não ficou disponível em 30 segundos.")
        threading.Thread(target=self._monitor, daemon=True, name="vpn-monitor").start()
        self.log("Serviço pronto. Configure e conecte a VPN pelo painel local.")

    def _start_listener(self, name, argv, port):
        process = self._spawn(name, argv)
        deadline = time.monotonic() + 5
        while not self._stopping.is_set() and process.poll() is None and time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError(f"Falha ao iniciar o serviço {name} do túnel.")

    @staticmethod
    def _stop_process(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def _block(self):
        self.network.close_gate()
        for name in ("proxy", "dns"):
            with self.lock:
                process = self._processes.pop(name, None)
            if process:
                self._stop_process(process)
        self._dns_servers = []
        self.network.block()
        self._active_network = None

    def _received_dns(self, vip):
        try:
            event = json.loads((self.runtime_dir / "tunnel-event.json").read_text())
            if event.get("vip") == vip and event.get("verb", "").startswith("up-"):
                received = VpnSettings(dns_servers=event.get("dns", [])).dns_servers
                if received:
                    return received
        except (OSError, ValueError, ValidationError):
            pass
        # Debian's resolve plugin consumes CP attributes before updown, so
        # PLUTO_DNS4_* can be empty even though the responder supplied DNS.
        # This private file belongs exclusively to that plugin, never Docker.
        try:
            values = []
            for line in (self.runtime_dir / "resolv.conf").read_text().splitlines():
                fields = line.split()
                if len(fields) >= 2 and fields[0] == "nameserver":
                    values.append(fields[1])
            return VpnSettings(dns_servers=values).dns_servers
        except (OSError, ValueError, ValidationError):
            pass
        return []

    def _refresh_network(self):
        if self._stopping.is_set():
            return False
        snapshot = self.engine.snapshot()
        self._snapshot = snapshot
        if not self._desired_connected or not snapshot["installed"] or not snapshot["vip"]:
            if self._active_network is not None:
                self._block()
                self.log("Túnel indisponível. Conexões do proxy encerradas.")
            return False
        if not snapshot["full_tunnel"]:
            self._block()
            self._error = "O FortiGate restringiu as redes do túnel; o acesso completo requer IPv4 0.0.0.0/0."
            self._state = "error"
            return False
        settings = self.store.get()
        dns = settings.dns_servers or self._received_dns(snapshot["vip"])
        if self.wireguard and any(ipaddress.IPv4Address(ip) in self.wireguard.network
                                  for ip in (snapshot["vip"], *dns)):
            self._block()
            raise ValueError("A rede WireGuard sobrepõe o VIP ou DNS do FortiGate. Ajuste WG_SUBNET.")
        signature = (snapshot["vip"], tuple(dns))
        if signature != self._active_network:
            self._block()
            self.network.configure(snapshot["vip"])
            lines = ["no-resolv", "no-hosts", "bind-interfaces", "listen-address=127.0.0.1",
                     "user=root", "group=root", "pid-file=", "cache-size=256", "log-facility=-"]
            if self.wireguard:
                lines.append(f"listen-address={self.wireguard.server_ip}")
            lines.extend(f"server={server}@{snapshot['vip']}" for server in dns)
            config = self.runtime_dir / "dnsmasq.conf"
            private_write(config, "\n".join(lines) + "\n")
            # --no-daemon avoids setgroups/setuid in this restricted container.
            self._start_listener("dns", ["dnsmasq", "--no-daemon", f"--conf-file={config}"], 53)
            config = self.runtime_dir / "3proxy.cfg"
            forward_proxy.write_config(config, snapshot["vip"], self._proxy_password)
            self._start_listener("proxy", ["3proxy", str(config)], forward_proxy.LISTEN_PORT)
            self._dns_servers = dns
            with self.lock:
                if self._stopping.is_set():
                    raise RuntimeError("Serviço em encerramento.")
                self.network.open()
            self._active_network = signature
        self._error = ""
        self._state = "connected"
        self._retry_count = 0
        return True

    def _resolve(self, gateway):
        if gateway == self._gateway_name and self._gateway_ips:
            return self._gateway_ips
        addresses = sorted({info[4][0] for info in socket.getaddrinfo(
            gateway, 500, socket.AF_INET, socket.SOCK_DGRAM)})
        if not addresses:
            raise ValueError("O gateway não possui um endereço IPv4 acessível.")
        for address in addresses:
            VpnSettings(gateway=address)
            if self.wireguard and ipaddress.IPv4Address(address) in self.wireguard.network:
                raise ValueError("A rede WireGuard sobrepõe o endereço do FortiGate. Ajuste WG_SUBNET.")
        self._gateway_name, self._gateway_ips = gateway, addresses
        return addresses

    def update_config(self, updates):
        if not self.operation_lock.acquire(blocking=False):
            raise BusyError("Aguarde a operação atual.")
        try:
            if self._busy:
                raise BusyError("Aguarde a operação atual.")
            metadata_only = set(updates).issubset({"fortios_url", "http_verify_tls"})
            if (self._desired_connected or self._snapshot["installed"]) and not metadata_only:
                raise BusyError("Desconecte a VPN antes de alterar a configuração.")
            self.store.update(updates)
            return self.store.public()
        finally:
            self.operation_lock.release()

    def import_config(self, data):
        if not self.operation_lock.acquire(blocking=False):
            raise BusyError("Aguarde a operação atual.")
        try:
            if self._busy:
                raise BusyError("Aguarde a operação atual.")
            if self._desired_connected or self._snapshot["installed"]:
                raise BusyError("Desconecte a VPN antes de importar a configuração.")
            self.store.import_legacy(parse_import(data))
            return self.store.public()
        finally:
            self.operation_lock.release()

    def clear_config(self):
        if not self.operation_lock.acquire(blocking=False):
            raise BusyError("Aguarde a operação atual.")
        try:
            if self._busy:
                raise BusyError("Aguarde a operação atual.")
            if self._desired_connected or self._snapshot["installed"]:
                raise BusyError("Desconecte a VPN antes de apagar a configuração.")
            self.store.clear()
            self._gateway_ips, self._gateway_name = [], ""
            return self.store.public()
        finally:
            self.operation_lock.release()

    def submit(self, operation: str, updates: dict | None = None) -> dict:
        if operation not in ("connect", "disconnect", "probe", "http-test"):
            raise ValueError("Operação inválida.")
        with self.lock:
            if self._busy or self._stopping.is_set():
                raise BusyError("Aguarde a operação atual.")
            if operation in ("connect", "probe") and self._desired_connected:
                raise BusyError("Desconecte a VPN antes de iniciar outra operação.")
            self._busy = True
            identifier = uuid.uuid4().hex
            job = {"id": identifier, "operation": operation, "state": "queued", "progress": 0,
                   "message": "Aguardando execução", "error": "", "result": None}
            self.jobs[identifier] = job
            while len(self.jobs) > 100:
                self.jobs.pop(next(iter(self.jobs)))
            self._pool.submit(self._execute, identifier, operation, updates or {})
            return copy.deepcopy(job)

    def _progress(self, job, value, message):
        with self.lock:
            self.jobs[job].update(progress=value, message=message)

    def _execute(self, identifier, operation, updates):
        with self.operation_lock:
            self.jobs[identifier]["state"] = "running"
            try:
                if updates:
                    if operation in ("disconnect", "http-test"):
                        raise ValueError("Salve a configuração antes desta operação.")
                    self.store.update(updates)
                if operation == "connect":
                    result = self._connect(identifier)
                elif operation == "disconnect":
                    result = self._disconnect(identifier)
                elif operation == "probe":
                    result = self._probe(identifier)
                else:
                    result = self._http_test()
                self.jobs[identifier].update(state="succeeded", progress=100,
                    message="Operação concluída", result=result)
            except Exception as exc:
                if operation in ("connect", "disconnect", "probe"):
                    self._desired_connected = False
                    try:
                        self._block()
                    except Exception:
                        self._fatal = True
                    if operation in ("connect", "disconnect") and not self._stopping.is_set():
                        for cleanup in (self.engine.terminate, self.engine.unload):
                            try:
                                cleanup()
                            except Exception:
                                self._fatal = True
                        try:
                            self._snapshot = self.engine.snapshot()
                        except Exception:
                            self._fatal = True
                    self._state = "error"
                if isinstance(exc, (ValueError, BusyError, RuntimeError)) and not isinstance(exc, ValidationError):
                    error = scrub_secrets(str(exc), self.known_secrets())
                elif isinstance(exc, ValidationError):
                    error = "Configuração inválida. Revise os campos informados."
                else:
                    error = map_engine_error(str(exc))
                self._error = error
                self.log(error)
                self.jobs[identifier].update(state="failed", progress=100, error=error, message=error)
            finally:
                with self.lock:
                    self._busy = False

    def _connect(self, job):
        if self._stopping.is_set():
            raise RuntimeError("Serviço em encerramento.")
        settings = self.store.get().validate_connect()
        self._state, self._error = "connecting", ""
        self._progress(job, 10, "Resolvendo gateway e carregando configuração")
        addresses = self._resolve(settings.gateway)
        self._write_charon_settings(settings)
        self.engine.reload()
        self.engine.terminate()
        private_write(self.runtime_dir / "resolv.conf", "")
        self.engine.load(settings, addresses[0])
        self._desired_connected = True
        self._last_attempt = time.monotonic()
        self._progress(job, 30, "Negociando IKEv2/IPsec com o FortiGate")
        self.engine.initiate()
        if self._stopping.is_set():
            raise RuntimeError("Serviço em encerramento.")
        self._progress(job, 85, "Iniciando o proxy e o DNS do túnel")
        for _ in range(25):
            if self._refresh_network():
                self.log("FortiGate conectado. Proxy disponível.")
                return {"vip": self._snapshot["vip"], "dns_servers": self._dns_servers}
            if self._snapshot["installed"] and not self._snapshot["full_tunnel"]:
                break
            time.sleep(0.2)
        raise RuntimeError(self._error or "O túnel de dados não foi instalado pelo FortiGate.")

    def _disconnect(self, job):
        self._state = "disconnecting"
        self._desired_connected = False
        self._progress(job, 20, "Encerrando o proxy e a VPN")
        self._block()
        self.engine.terminate()
        self.engine.unload()
        self._snapshot = {"installed": False, "ike_established": False, "vip": None,
                          "remote_ts": [], "full_tunnel": False}
        self._state, self._error = "disconnected", ""
        self.log("FortiGate desconectado. Proxy encerrado.")
        return {}

    def _probe(self, job):
        original = self.store.get().validate_connect()
        if self.engine.snapshot()["installed"]:
            raise BusyError("Desconecte os túneis antes de sondar propostas.")
        self._state = "probing"
        gateway = self._resolve(original.gateway)[0]
        name = "forticlient-probe-" + uuid.uuid4().hex[:12]
        for index, (label, ike, esp) in enumerate(PROBE_CANDIDATES):
            self._progress(job, int(index / len(PROBE_CANDIDATES) * 100), f"Sondando {label}")
            settings = original.model_copy(update={"user": name, "eap_identity": name,
                "local_id": name, "password": secrets.token_urlsafe(32),
                "ike_proposals": ike, "esp_proposals": esp})
            logs = []
            try:
                self.engine.load(settings, gateway, name)
                try:
                    logs = self.engine.initiate(name, timeout=10)
                except Exception as exc:
                    logs = getattr(exc, "vpn_logs", [])
            finally:
                try:
                    self.engine.terminate(name)
                except Exception:
                    self._fatal = True
                    raise RuntimeError("Não foi possível encerrar a sondagem; o container será reiniciado.") from None
                finally:
                    self.engine.unload(name)
            if any("selected proposal: ike" in line.lower() for line in logs):
                self._state = "disconnected"
                return {"ike_proposals": ike.replace(" ", ""), "esp_proposals": esp.replace(" ", ""),
                        "name": label, "ike_only": True,
                        "message": "Proposta IKE identificada. Autenticação e ESP ainda precisam ser validados."}
        raise RuntimeError("Nenhuma proposta IKE confirmada pelo gateway.")

    def _http_test(self):
        settings = self.store.get()
        if not self.network.ready or not settings.fortios_url:
            raise ValueError("Conecte a VPN e configure o endereço do painel FortiOS.")
        return test_http(settings.fortios_url, self._snapshot["vip"], self._dns_servers,
                         verify_tls=settings.http_verify_tls)

    def _monitor(self):
        while not self._stopping.wait(2):
            with self.lock:
                processes = [process for name, process in self._processes.items()
                             if name in ("charon", "wireguard")]
            if any(process.poll() is not None for process in processes) or self._fatal:
                self.log("Processo essencial indisponível; reiniciando o container.")
                self._fatal = True
                os.kill(os.getpid(), signal.SIGTERM)
                return
            if not self.operation_lock.acquire(blocking=False):
                continue
            try:
                if any(process.poll() is not None for name, process in self._processes.copy().items()
                       if name in ("proxy", "dns")):
                    self._block()
                    self.log("Serviço do túnel interrompido. Reiniciando o proxy e o DNS.")
                if self._desired_connected and not self._refresh_network():
                    self._state = "connecting" if not self._error else "error"
                    if (not self._snapshot["installed"] and not self._error and
                            time.monotonic() - self._last_attempt > 30 and self._retry_count < 3):
                        self._last_attempt = time.monotonic()
                        self._retry_count += 1
                        try:
                            self.engine.initiate(timeout=15)
                        except Exception:
                            self.log("Reconexão ainda indisponível; próxima tentativa será limitada.")
                    elif not self._snapshot["installed"] and self._retry_count >= 3:
                        self._state = "error"
                        self._error = ("A reconexão não foi concluída após três tentativas. "
                                       "Desconecte e conecte novamente pelo painel.")
            except Exception:
                try:
                    self._block()
                except Exception:
                    self._fatal = True
                self._state = "error"
                self._error = "Motor VPN indisponível. O proxy está bloqueado."
            finally:
                self.operation_lock.release()

    def status(self):
        with self.lock:
            return {"state": self._state, "connected": bool(self.network.ready),
                    "busy": self._busy, "vip": self._snapshot["vip"], "error": self._error,
                    "ike_established": self._snapshot["ike_established"],
                    "gateway_ips": list(self._gateway_ips), "dns_servers": list(self._dns_servers),
                    "negotiated_remote_ts": self._snapshot["remote_ts"],
                    "browser_access": self.proxy_info(), "wireguard": self.wireguard_info()}

    def diagnostics(self):
        return build_diagnostics(self.store.public(), self.status(), self.logs_snapshot(), self.known_secrets())

    def logs_snapshot(self):
        with self.lock:
            return list(self.lines)

    def healthy(self):
        with self.lock:
            return not self._fatal and all(process.poll() is None for process in self._processes.values())

    def close(self):
        with self.lock:
            self._stopping.set()
            self._desired_connected = False
        # Stop routing before terminating daemons, even if an operation is busy.
        try:
            self._block()
        except Exception:
            pass
        with self.lock:
            processes = list(self._processes.values())
        for process in processes:
            self._stop_process(process)
        self._pool.shutdown(wait=True, cancel_futures=True)
        # An operation that was inside VICI when SIGTERM arrived has now ended.
        # Ensure no routing changes survived that operation before exiting.
        try:
            self._block()
        except Exception:
            pass
