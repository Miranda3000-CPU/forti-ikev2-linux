"""HTTP diagnostics with DNS, source address and TLS confined to the VPN."""

from __future__ import annotations

import ipaddress
import secrets
import socket
import struct
import time

import httpx

from .config import VpnSettings


class DNSResponseError(ValueError):
    """A bounded DNS message did not answer our query safely."""


class _TruncatedDNS(DNSResponseError):
    pass


def _hostname(value: str) -> str:
    try:
        name = value.rstrip(".").encode("idna").decode("ascii").lower()
        labels = name.split(".")
        if not name or len(name) > 253 or any(
            not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
            or any(not (char.isascii() and (char.isalnum() or char == "-")) for char in label)
            for label in labels
        ):
            raise ValueError
    except (UnicodeError, ValueError):
        raise ValueError("Hostname inválido para o teste HTTP.") from None
    if name == "localhost" or name.endswith(".localhost"):
        raise ValueError("O teste HTTP deve apontar para um serviço remoto da VPN.")
    return name


def _usable_ipv4(value: str, source_ip: str | None = None) -> str:
    try:
        address = ipaddress.IPv4Address(value)
        if (address.is_unspecified or address.is_loopback or address.is_link_local
                or address.is_multicast or int(address) == 0xffffffff
                or str(address) == source_ip):
            raise ValueError
    except ValueError:
        raise ValueError("Use um destino IPv4 remoto, fora de loopback e link-local.") from None
    return str(address)


def _read_name(packet: bytes, offset: int) -> tuple[str, int]:
    labels, visited = [], set()
    end = None
    expanded_length = 0
    for _ in range(128):
        if offset >= len(packet) or offset in visited:
            raise DNSResponseError("Nome DNS truncado ou ponteiro circular.")
        visited.add(offset)
        length = packet[offset]
        if length & 0xc0 == 0xc0:
            if offset + 1 >= len(packet):
                raise DNSResponseError("Ponteiro DNS truncado.")
            pointer = ((length & 0x3f) << 8) | packet[offset + 1]
            if pointer >= offset:  # DNS compression references an earlier occurrence.
                raise DNSResponseError("Ponteiro DNS inválido.")
            if end is None:
                end = offset + 2
            offset = pointer
            continue
        if length & 0xc0:
            raise DNSResponseError("Formato de label DNS não suportado.")
        offset += 1
        if length == 0:
            return ".".join(labels).lower(), end if end is not None else offset
        if length > 63 or offset + length > len(packet):
            raise DNSResponseError("Label DNS truncado.")
        try:
            label = packet[offset:offset + length].decode("ascii")
        except UnicodeDecodeError:
            raise DNSResponseError("Label DNS não ASCII.") from None
        if "." in label:
            raise DNSResponseError("Label DNS inválido.")
        labels.append(label)
        expanded_length += length + 1
        if expanded_length > 254:
            raise DNSResponseError("Nome DNS excede o limite do protocolo.")
        offset += length
    raise DNSResponseError("Nome DNS excede o limite de compressão.")


def _query_packet(hostname: str, identifier: int) -> bytes:
    name = b"".join(bytes([len(label)]) + label.encode("ascii") for label in hostname.split(".")) + b"\0"
    return struct.pack("!6H", identifier, 0x0100, 1, 0, 0, 0) + name + struct.pack("!2H", 1, 1)


def _parse_response(packet: bytes, identifier: int, hostname: str) -> tuple[list[str], str]:
    if not 12 <= len(packet) <= 65535:
        raise DNSResponseError("Tamanho de resposta DNS inválido.")
    response_id, flags, questions, answers, authority, additional = struct.unpack_from("!6H", packet)
    if response_id != identifier or not flags & 0x8000 or flags & 0x7800 or flags & 0x000f:
        raise DNSResponseError("Resposta DNS não corresponde à consulta ou retornou erro.")
    if questions != 1 or answers + authority + additional > 512:
        raise DNSResponseError("Contagem de registros DNS inválida.")
    if flags & 0x0200:
        raise _TruncatedDNS("Resposta DNS exige transporte TCP.")
    question, offset = _read_name(packet, 12)
    if offset + 4 > len(packet) or question != hostname or struct.unpack_from("!2H", packet, offset) != (1, 1):
        raise DNSResponseError("A pergunta da resposta DNS não corresponde à consulta A.")
    offset += 4
    addresses: dict[str, list[str]] = {}
    aliases: dict[str, str] = {}
    for index in range(answers + authority + additional):
        owner, offset = _read_name(packet, offset)
        if offset + 10 > len(packet):
            raise DNSResponseError("Registro DNS truncado.")
        kind, record_class, _, length = struct.unpack_from("!2HIH", packet, offset)
        offset += 10
        end = offset + length
        if end > len(packet):
            raise DNSResponseError("Dados do registro DNS truncados.")
        if index < answers and record_class == 1:
            if kind == 1:
                if length != 4:
                    raise DNSResponseError("Registro A possui tamanho inválido.")
                addresses.setdefault(owner, []).append(str(ipaddress.IPv4Address(packet[offset:end])))
            elif kind == 5:
                alias, consumed = _read_name(packet, offset)
                if consumed != end or not alias or (owner in aliases and aliases[owner] != alias):
                    raise DNSResponseError("Registro CNAME inválido.")
                aliases[owner] = _hostname(alias)
        offset = end
    if offset != len(packet):
        raise DNSResponseError("Resposta DNS contém dados fora dos registros declarados.")
    current, visited = hostname, set()
    for _ in range(8):
        if current in visited:
            raise DNSResponseError("Cadeia CNAME circular.")
        visited.add(current)
        if current in addresses:
            return list(dict.fromkeys(addresses[current])), current
        if current not in aliases:
            return [], current
        current = aliases[current]
    raise DNSResponseError("Cadeia CNAME excede o limite permitido.")


def _receive_exact(connection, size: int, deadline: float) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Tempo esgotado ao receber DNS TCP.")
        connection.settimeout(remaining)
        chunk = connection.recv(size - len(chunks))
        if not chunk:
            raise DNSResponseError("Resposta DNS TCP incompleta.")
        chunks.extend(chunk)
    return bytes(chunks)


def _exchange(packet: bytes, server: str, source_ip: str, timeout: float, tcp=False) -> bytes:
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM) as connection:
        connection.settimeout(timeout)
        connection.bind((source_ip, 0))
        connection.connect((server, 53))
        if tcp:
            connection.sendall(struct.pack("!H", len(packet)) + packet)
            length = struct.unpack("!H", _receive_exact(connection, 2, deadline))[0]
            if length < 12:
                raise DNSResponseError("Tamanho de resposta DNS TCP inválido.")
            return _receive_exact(connection, length, deadline)
        connection.send(packet)
        return connection.recv(65535)


def _resolve_ipv4(hostname: str, source_ip: str, dns_servers: list[str]) -> list[str]:
    if not dns_servers:
        raise ValueError("Configure servidores DNS do túnel para testar um hostname.")
    servers = [_usable_ipv4(server, source_ip) for server in dns_servers]
    deadline = time.monotonic() + 5
    current, visited = hostname, set()
    for _ in range(8):
        if current in visited:
            raise DNSResponseError("Cadeia CNAME circular.")
        visited.add(current)
        identifier = secrets.randbits(16)
        query = _query_packet(current, identifier)
        next_name = None
        for server in servers:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                response = _exchange(query, server, source_ip, min(2, remaining))
                try:
                    addresses, canonical = _parse_response(response, identifier, current)
                except _TruncatedDNS:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    response = _exchange(query, server, source_ip, remaining, tcp=True)
                    addresses, canonical = _parse_response(response, identifier, current)
                if addresses:
                    return [_usable_ipv4(address, source_ip) for address in addresses]
                if canonical != current:
                    next_name = canonical
                    break
            except (OSError, DNSResponseError):
                continue
        if next_name is None:
            raise RuntimeError("Não foi possível resolver o hostname pelos servidores DNS da VPN.")
        current = next_name
    raise DNSResponseError("Cadeia CNAME excede o limite permitido.")


def test_http(url: str, source_ip: str, dns_servers: list[str], *, verify_tls: bool = True) -> dict:
    """Resolve through the tunnel; retain SNI and apply the configured TLS check."""
    VpnSettings(fortios_url=url)
    source_ip = _usable_ipv4(source_ip)
    original = httpx.URL(url)
    if not original.host:
        raise ValueError("Configure o endereço do painel FortiOS antes do teste HTTP.")
    try:
        ipaddress.IPv4Address(original.host)
    except ipaddress.AddressValueError:
        hostname = _hostname(original.host)
        addresses = _resolve_ipv4(hostname, source_ip, dns_servers)
        address = _usable_ipv4(addresses[0], source_ip)
    else:
        address = _usable_ipv4(original.host, source_ip)
    transport = httpx.HTTPTransport(local_address=source_ip, retries=0, verify=verify_tls, trust_env=False)
    with httpx.Client(transport=transport, timeout=15, follow_redirects=False, trust_env=False) as client:
        # The TCP transport sees a numeric address. Host and certificate validation
        # retain the original hostname; no OS resolver or proxy resolves it again.
        target = original.copy_with(host=address, fragment="")
        with client.stream("GET", target, headers={"Host": original.netloc.decode("ascii")},
                           extensions={"sni_hostname": original.host}) as response:
            return {"status_code": response.status_code, "reachable": True}


# This is a diagnostic action, not a pytest test collected on import.
test_http.__test__ = False
