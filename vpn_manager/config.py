"""Configuração validada e persistência do único runtime Linux em container.

Copyright (C) 2026 Jeiel Miranda. GPL-3.0-or-later.
"""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .profiles import CRYPTO_PROFILES, split_proposals

_DOCUMENTATION_NETS = tuple(ipaddress.IPv4Network(value) for value in (
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24",
))
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def _reject_controls(value: str) -> str:
    if _CONTROL.search(value):
        raise ValueError("Caracteres de controle não são permitidos.")
    return value


class VpnSettings(BaseModel):
    """Preferências portáveis; dados nunca são executados como shell."""

    model_config = ConfigDict(
        extra="forbid", strict=True, hide_input_in_errors=True, validate_assignment=True,
    )

    gateway: str = Field(default="", max_length=253)
    user: str = Field(default="", max_length=256)
    password: str = Field(default="", max_length=4096, repr=False)
    psk: str = Field(default="", max_length=4096, repr=False)
    save_credentials: bool = True
    crypto_profile: Literal["auto", "high", "standard", "modern", "legacy"] = "auto"
    auth_method: Literal["eap-mschapv2", "eap-md5", "eap-gtc"] = "eap-mschapv2"
    virtual_ip: str = "0.0.0.0"
    remote_ts: str = "0.0.0.0/0"
    local_id: str = Field(default="", max_length=256)
    remote_id: str = Field(default="%any", max_length=256)
    eap_identity: str = Field(default="", max_length=256)
    ike_proposals: str = Field(default="", max_length=4096)
    esp_proposals: str = Field(default="", max_length=4096)
    ike_lifetime: int = Field(default=86400, ge=60, le=604800)
    esp_lifetime: int = Field(default=43200, ge=60, le=604800)
    dpd_delay: str = "5s"
    force_encapsulation: bool = True
    mobike: bool = False
    nat_keepalive: int = Field(default=300, ge=0, le=86400)
    charon_loglevel: int = Field(default=1, ge=0, le=2)
    dns_servers: list[str] = Field(default_factory=list, max_length=8)
    fortios_url: str = Field(default="", max_length=2048)
    http_verify_tls: bool = True

    @field_validator("*", mode="before")
    @classmethod
    def no_controls(cls, value: Any) -> Any:
        if isinstance(value, str):
            _reject_controls(value)
        return value

    @field_validator("gateway")
    @classmethod
    def gateway_address(cls, value: str) -> str:
        value = value.strip().rstrip(".")
        if not value:
            return ""
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            if re.fullmatch(r"[0-9.]+", value):
                raise ValueError("Endereço IPv4 do gateway inválido.") from None
            try:
                hostname = value.encode("idna").decode("ascii").lower()
            except UnicodeError:
                raise ValueError("Hostname do gateway inválido.") from None
            if any(not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                   for label in hostname.split(".")):
                raise ValueError("Informe somente o hostname ou IPv4 do gateway, sem porta ou URL.")
            return hostname
        if addr.version != 4:
            raise ValueError("O transporte FortiGate desta versão requer IPv4.")
        if any(addr in network for network in _DOCUMENTATION_NETS):
            raise ValueError("O gateway está em uma faixa de exemplo. Informe o gateway real.")
        if addr.is_unspecified or addr.is_multicast or addr.is_loopback or int(addr) == 0xffffffff:
            raise ValueError("Endereço do gateway não utilizável.")
        return str(addr)

    @field_validator("virtual_ip")
    @classmethod
    def requested_vip(cls, value: str) -> str:
        try:
            addr, separator, prefix = value.strip().partition("/")
            if separator and prefix != "32":
                raise ValueError
            parsed = ipaddress.IPv4Address(addr)
            if parsed.is_multicast or parsed.is_loopback or int(parsed) == 0xffffffff:
                raise ValueError
            return str(parsed)
        except ValueError:
            raise ValueError("Informe um VIP IPv4, IPv4/32 ou 0.0.0.0 para atribuição dinâmica.") from None

    @field_validator("remote_ts")
    @classmethod
    def traffic_selectors(cls, value: str) -> str:
        try:
            items = value.split(",")
            if not items or len(items) > 64:
                raise ValueError
            networks = [ipaddress.IPv4Network(item.strip(), strict=False) for item in items]
            return ",".join(dict.fromkeys(str(network) for network in networks))
        except ValueError:
            raise ValueError("Seletores remotos devem ser redes IPv4 em CIDR separadas por vírgula.") from None

    @field_validator("ike_proposals", "esp_proposals")
    @classmethod
    def proposals(cls, value: str) -> str:
        if not value:
            return ""
        items = value.split(",")
        if any(not re.fullmatch(r"[A-Za-z0-9_-]+", item.strip()) for item in items):
            raise ValueError("Propostas devem conter algoritmos separados por vírgula.")
        return ",".join(item.strip() for item in items)

    @field_validator("dpd_delay")
    @classmethod
    def dpd_interval(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9]{1,6}[smh]?", value):
            raise ValueError("Intervalo DPD inválido; use segundos ou sufixos s, m, h.")
        return value

    @field_validator("dns_servers")
    @classmethod
    def ipv4_dns(cls, values: list[str]) -> list[str]:
        result = []
        for value in values:
            try:
                _reject_controls(value)
                address = ipaddress.IPv4Address(value)
                if address.is_unspecified or address.is_multicast or address.is_loopback or int(address) == 0xffffffff:
                    raise ValueError
            except ValueError:
                raise ValueError("Servidores DNS devem ser endereços IPv4 utilizáveis.") from None
            if str(address) not in result:
                result.append(str(address))
        return result

    @field_validator("fortios_url")
    @classmethod
    def panel_url(cls, value: str) -> str:
        if not value:
            return ""
        try:
            parsed = urlsplit(value)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError
            if parsed.username is not None or parsed.password is not None or "\\" in value:
                raise ValueError
            parsed.port
        except ValueError:
            raise ValueError("O endereço do painel deve ser uma URL HTTP/HTTPS sem credenciais.") from None
        return value

    def validate_connect(self) -> "VpnSettings":
        missing = []
        for field, label in (("gateway", "gateway"), ("user", "usuário"),
                             ("password", "senha"), ("psk", "PSK")):
            value = getattr(self, field)
            if not value or (field in ("gateway", "user") and not value.strip()):
                missing.append(label)
        if missing:
            raise ValueError("Preencha os campos obrigatórios: " + ", ".join(missing) + ".")
        return self


def build_connection(
    settings: VpnSettings,
    resolved_gateway: str,
    connection_name: str = "forticlient",
    if_id: int = 42,
) -> dict[str, Any]:
    """Retorna o payload real de ``vici.Session.load_conn``.

    A conexão é uma seção nomeada no protocolo; ``name`` não é uma opção da
    seção. Credenciais são enviadas separadamente por ``load_shared``.
    """
    settings.validate_connect()
    if not _NAME.fullmatch(connection_name):
        raise ValueError("Nome de conexão inválido.")
    try:
        remote = str(ipaddress.IPv4Address(resolved_gateway))
    except ipaddress.AddressValueError:
        raise ValueError("O gateway resolvido deve ser IPv4.") from None
    if isinstance(if_id, bool) or not isinstance(if_id, int) or not 1 <= if_id <= 0xffffffff:
        raise ValueError("Identificador XFRM inválido.")
    profile = CRYPTO_PROFILES[settings.crypto_profile]
    return {connection_name: {
        "version": "2",
        "remote_addrs": [remote],
        "proposals": split_proposals(settings.ike_proposals or profile["ike"]),
        "encap": "yes" if settings.force_encapsulation else "no",
        "mobike": "yes" if settings.mobike else "no",
        "dpd_delay": settings.dpd_delay,
        "keyingtries": "3",
        "rekey_time": f"{settings.ike_lifetime}s",
        "vips": [settings.virtual_ip],
        "local": {
            "auth": settings.auth_method,
            "id": settings.local_id or settings.user,
            "eap_id": settings.eap_identity or settings.user,
        },
        "remote": {"auth": "psk", "id": settings.remote_id},
        "children": {connection_name: {
            "local_ts": ["dynamic"],
            "remote_ts": settings.remote_ts.split(","),
            "esp_proposals": split_proposals(settings.esp_proposals or profile["esp"]),
            "dpd_action": "restart",
            "updown": "/usr/local/bin/python -m vpn_manager.updown",
            "mode": "tunnel",
            "rekey_time": f"{settings.esp_lifetime}s",
            "if_id_in": str(if_id),
            "if_id_out": str(if_id),
        }},
    }}


def _check_path(path: Path) -> None:
    """Não segue links em caminhos de dados controlados pelo serviço."""
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise ValueError("O caminho da configuração não pode conter links simbólicos.")


class ConfigStore:
    """Configuração atômica privada; segredos não salvos vivem só na sessão."""

    def __init__(self, path: str | Path = "/data/config.json") -> None:
        self.path = Path(path).absolute()
        self._current = VpnSettings()

    def get(self) -> VpnSettings:
        return self._current.model_copy(deep=True)

    @property
    def current(self) -> VpnSettings:
        return self.get()

    def load(self) -> VpnSettings:
        _check_path(self.path)
        try:
            descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            self._current = VpnSettings()
            return self.get()
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError("A configuração deve ser um arquivo regular.")
            with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
                descriptor = -1
                data = json.load(handle)
            if not isinstance(data, dict):
                raise ValueError
            self._current = VpnSettings.model_validate(data)
        except (UnicodeError, json.JSONDecodeError, ValidationError, ValueError):
            raise ValueError("Arquivo de configuração inválido ou corrompido.") from None
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        return self.get()

    def save(self, settings: VpnSettings) -> VpnSettings:
        # Validate again in case a caller used model_construct/model_copy(update).
        settings = VpnSettings.model_validate(settings.model_dump())
        _check_path(self.path)
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        _check_path(self.path)
        os.chmod(self.path.parent, 0o700)
        data = settings.model_dump()
        if not settings.save_credentials:
            data["password"] = ""
            data["psk"] = ""
        descriptor, temporary = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = -1
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            _check_path(self.path)
            os.replace(temporary, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
        self._current = settings.model_copy(deep=True)
        return self.get()

    def update(self, updates: dict[str, Any]) -> VpnSettings:
        data = self._current.model_dump()
        data.update(updates)
        return self.save(VpnSettings.model_validate(data))

    def public(self) -> dict[str, Any]:
        result = self._current.model_dump(exclude={"password", "psk"})
        result.update(password_saved=bool(self._current.password), psk_saved=bool(self._current.psk))
        return result

    def clear(self) -> VpnSettings:
        _check_path(self.path)
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        self._current = VpnSettings()
        return self.get()

    def import_legacy(self, data: dict[str, Any]) -> VpnSettings:
        """Importação explícita dos campos portáveis da GUI ou de ``VPN_*``."""
        if not isinstance(data, dict):
            raise ValueError("A configuração importada deve ser um objeto.")
        converted: dict[str, Any] = {}
        mapping = {
            "VPN_GATEWAY": "gateway", "VPN_USER": "user", "VPN_PASSWORD": "password",
            "VPN_PSK": "psk", "VPN_VIRTUAL_IP": "virtual_ip", "VPN_REMOTE_TS": "remote_ts",
            "VPN_LOCAL_ID": "local_id", "VPN_REMOTE_ID": "remote_id", "VPN_EAP_IDENTITY": "eap_identity",
            "VPN_IKE_PROPOSALS": "ike_proposals", "VPN_ESP_PROPOSALS": "esp_proposals",
            "VPN_IKE_LIFETIME": "ike_lifetime", "VPN_ESP_LIFETIME": "esp_lifetime",
            "VPN_DPD_DELAY": "dpd_delay", "VPN_FORCE_ENCAPSULATION": "force_encapsulation",
            "VPN_MOBIKE": "mobike", "VPN_NAT_KEEPALIVE": "nat_keepalive",
            "VPN_CHARON_LOGLEVEL": "charon_loglevel", "VPN_DNS_SERVERS": "dns_servers",
            "VPN_AUTH_METHOD": "auth_method", "VPN_CRYPTO_PROFILE": "crypto_profile",
            "VPN_SAVE_CREDENTIALS": "save_credentials", "VPN_FORTIOS_URL": "fortios_url",
            "VPN_HTTP_VERIFY_TLS": "http_verify_tls",
        }
        booleans = {"save_credentials", "force_encapsulation", "mobike", "http_verify_tls"}
        integers = {"ike_lifetime", "esp_lifetime", "nat_keepalive", "charon_loglevel"}
        for key, value in data.items():
            target = mapping.get(key, key)
            if target not in VpnSettings.model_fields:
                continue  # Native engine/VIP strategy/local interface settings are discarded.
            if isinstance(value, str) and target in booleans:
                if value.lower().strip() not in ("1", "0", "true", "false", "yes", "no"):
                    raise ValueError("Valor booleano inválido na importação.")
                value = value.lower().strip() in ("1", "true", "yes")
            elif isinstance(value, str) and target in integers:
                try:
                    value = int(value)
                except ValueError:
                    raise ValueError("Valor inteiro inválido na importação.") from None
            elif isinstance(value, str) and target == "dns_servers":
                value = [item.strip() for item in value.split(",") if item.strip()]
            if target in ("password", "psk") and isinstance(value, str) and value.startswith("DPAPI:"):
                raise ValueError("Credenciais DPAPI não são portáveis. Informe senha e PSK novamente.")
            converted[target] = value
        # The former container appended this group, while GUI profiles are already complete.
        group = data.get("VPN_ESP_DH_GROUP", "modp8192")
        if group and "VPN_ESP_PROPOSALS" in data:
            if not isinstance(group, str) or not re.fullmatch(r"(?:modp|ecp|curve)[A-Za-z0-9_-]+", group):
                raise ValueError("Grupo DH inválido na importação.")
            proposals = split_proposals(converted["esp_proposals"])
            converted["esp_proposals"] = ",".join(
                item if re.search(r"-(?:modp\d+|ecp\d+|curve\d+)$", item) else item + "-" + group
                for item in proposals
            )
        if not converted:
            raise ValueError("Nenhuma configuração VPN portável foi encontrada na importação.")
        return self.update(converted)
