"""DNS wire boundaries and Host/TLS identity for the real HTTP diagnostic."""

from __future__ import annotations

import ipaddress
import socket
import struct
import time
import unittest
from unittest.mock import MagicMock, patch

import httpx

from vpn_manager import tunnel_http as tunnel


HOST = "fortios.corp.example"
ALIAS = "firewall.corp.example"
VIP = "10.64.4.10"
DNS = "10.55.1.53"
REMOTE = "10.55.1.100"
IDENTIFIER = 0x1234


def name(value):
    return b"".join(bytes([len(label)]) + label.encode() for label in value.split(".")) + b"\0"


def a_record(owner=HOST, address=REMOTE):
    owner = name(owner) if isinstance(owner, str) else owner
    return owner + struct.pack("!2HIH", 1, 1, 60, 4) + ipaddress.IPv4Address(address).packed


def cname_record(owner=HOST, target=ALIAS):
    owner = name(owner) if isinstance(owner, str) else owner
    data = name(target) if isinstance(target, str) else target
    return owner + struct.pack("!2HIH", 5, 1, 60, len(data)) + data


def answer(records=(), *, hostname=HOST, flags=0x8180, identifier=IDENTIFIER, additional=()):
    return (struct.pack("!6H", identifier, flags, 1, len(records), 0, len(additional))
            + name(hostname) + struct.pack("!2H", 1, 1) + b"".join(records) + b"".join(additional))


class DNSParserTests(unittest.TestCase):
    def test_query_encodes_only_a_question(self):
        packet = tunnel._query_packet(HOST, IDENTIFIER)
        self.assertEqual(struct.unpack_from("!6H", packet), (IDENTIFIER, 0x0100, 1, 0, 0, 0))
        self.assertEqual(packet[12:], name(HOST) + b"\0\1\0\1")

    def test_a_answers_and_compressed_owner(self):
        packet = answer([a_record(b"\xc0\x0c"), a_record(address="10.55.1.101"), a_record()])
        self.assertEqual(tunnel._parse_response(packet, IDENTIFIER, HOST), ([REMOTE, "10.55.1.101"], HOST))

    def test_cname_with_matching_a_answer(self):
        packet = answer([cname_record(), a_record(ALIAS)])
        self.assertEqual(tunnel._parse_response(packet, IDENTIFIER, HOST), ([REMOTE], ALIAS))

    def test_cname_requires_a_followup_question_if_target_not_in_answer(self):
        packet = answer([cname_record()], additional=[a_record(ALIAS)])
        self.assertEqual(tunnel._parse_response(packet, IDENTIFIER, HOST), ([], ALIAS))

    def test_unrelated_answers_are_not_used(self):
        self.assertEqual(tunnel._parse_response(answer([a_record(ALIAS)]), IDENTIFIER, HOST), ([], HOST))

    def test_bad_header_id_query_flag_rcode_and_question_are_rejected(self):
        packets = [b"short", answer(identifier=99), answer(flags=0x0100), answer(flags=0x8183),
                   answer(flags=0x8980), answer(hostname=ALIAS)]
        for packet in packets:
            with self.subTest(packet=packet[:12]), self.assertRaises(tunnel.DNSResponseError):
                tunnel._parse_response(packet, IDENTIFIER, HOST)

    def test_truncated_flag_requests_tcp(self):
        with self.assertRaises(tunnel._TruncatedDNS):
            tunnel._parse_response(answer(flags=0x8380), IDENTIFIER, HOST)

    def test_compression_loops_and_forward_pointers_are_rejected(self):
        header = struct.pack("!6H", IDENTIFIER, 0x8180, 1, 0, 0, 0)
        for data in (b"\xc0\x0c", b"\xc0\xff", b"\xc0", b"\x40x", b"\x05abc"):
            with self.subTest(data=data), self.assertRaises(tunnel.DNSResponseError):
                tunnel._parse_response(header + data + b"\0\1\0\1", IDENTIFIER, HOST)

    def test_truncated_record_and_invalid_a_size_are_rejected(self):
        bad_a = name(HOST) + struct.pack("!2HIH", 1, 1, 60, 3) + b"abc"
        for packet in (answer([a_record()])[:-1], answer([bad_a]), answer([a_record()]) + b"junk"):
            with self.subTest(packet=packet[-12:]), self.assertRaises(tunnel.DNSResponseError):
                tunnel._parse_response(packet, IDENTIFIER, HOST)

    def test_cname_cycles_and_rdlength_mismatch_are_rejected(self):
        circular = answer([cname_record(HOST, ALIAS), cname_record(ALIAS, HOST)])
        self_pointer = answer([cname_record(target=b"\xc0\x0c")])
        for packet in (circular, self_pointer):
            with self.subTest(packet=packet[-12:]), self.assertRaises(tunnel.DNSResponseError):
                tunnel._parse_response(packet, IDENTIFIER, HOST)

    def test_excessive_record_counts_are_rejected_before_iteration(self):
        packet = struct.pack("!6H", IDENTIFIER, 0x8180, 1, 513, 0, 0) + name(HOST) + b"\0\1\0\1"
        with self.assertRaises(tunnel.DNSResponseError):
            tunnel._parse_response(packet, IDENTIFIER, HOST)


class DNSResolverTests(unittest.TestCase):
    def setUp(self):
        self.identifiers = patch.object(tunnel.secrets, "randbits", return_value=IDENTIFIER)
        self.identifiers.start()
        self.addCleanup(self.identifiers.stop)

    def test_udp_socket_is_bound_to_vip_and_connected_to_explicit_dns(self):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.recv.return_value = answer([a_record()])
        with patch.object(tunnel.socket, "socket", return_value=connection) as factory:
            with patch.object(socket, "getaddrinfo", side_effect=AssertionError("OS DNS used")):
                self.assertEqual(tunnel._resolve_ipv4(HOST, VIP, [DNS]), [REMOTE])
        factory.assert_called_once_with(socket.AF_INET, socket.SOCK_DGRAM)
        connection.bind.assert_called_once_with((VIP, 0))
        connection.connect.assert_called_once_with((DNS, 53))
        connection.send.assert_called_once_with(tunnel._query_packet(HOST, IDENTIFIER))

    def test_tcp_fallback_also_binds_vip_and_handles_partial_reads(self):
        udp, tcp = MagicMock(), MagicMock()
        udp.__enter__.return_value, tcp.__enter__.return_value = udp, tcp
        packet = answer([a_record()])
        udp.recv.return_value = answer(flags=0x8380)
        length = struct.pack("!H", len(packet))
        tcp.recv.side_effect = [length[:1], length[1:], packet[:7], packet[7:]]
        with patch.object(tunnel.socket, "socket", side_effect=[udp, tcp]) as factory:
            self.assertEqual(tunnel._resolve_ipv4(HOST, VIP, [DNS]), [REMOTE])
        self.assertEqual(factory.call_args_list[1].args, (socket.AF_INET, socket.SOCK_STREAM))
        tcp.bind.assert_called_once_with((VIP, 0))
        tcp.connect.assert_called_once_with((DNS, 53))
        query = tunnel._query_packet(HOST, IDENTIFIER)
        tcp.sendall.assert_called_once_with(struct.pack("!H", len(query)) + query)

    def test_resolves_cname_with_followup_through_same_tunnel(self):
        with patch.object(tunnel, "_exchange", side_effect=[
            answer([cname_record()]), answer([a_record(ALIAS)], hostname=ALIAS),
        ]) as exchange:
            self.assertEqual(tunnel._resolve_ipv4(HOST, VIP, [DNS]), [REMOTE])
        self.assertEqual(exchange.call_args_list[1].args[:3], (tunnel._query_packet(ALIAS, IDENTIFIER), DNS, VIP))

    def test_falls_back_to_next_explicit_dns_without_os_resolver(self):
        with patch.object(tunnel, "_exchange", side_effect=[socket.timeout(), answer([a_record()])]) as exchange:
            self.assertEqual(tunnel._resolve_ipv4(HOST, VIP, [DNS, "10.55.1.54"]), [REMOTE])
        self.assertEqual(exchange.call_args_list[1].args[1], "10.55.1.54")

    def test_private_error_detail_is_not_returned_on_dns_failure(self):
        with patch.object(tunnel, "_exchange", side_effect=OSError("PRIVATE")):
            with self.assertRaisesRegex(RuntimeError, "servidores DNS da VPN") as caught:
                tunnel._resolve_ipv4(HOST, VIP, [DNS])
        self.assertNotIn("PRIVATE", str(caught.exception))

    def test_dns_rebinding_to_local_target_is_rejected(self):
        for address in ("127.0.0.1", "169.254.169.254", "224.0.0.1", "0.0.0.0", VIP):
            with self.subTest(address=address), patch.object(tunnel, "_exchange", return_value=answer([a_record(address=address)])):
                with self.assertRaises(ValueError):
                    tunnel._resolve_ipv4(HOST, VIP, [DNS])

    def test_cname_cycles_across_packets_are_bounded(self):
        with patch.object(tunnel, "_exchange", side_effect=[
            answer([cname_record()]), answer([cname_record(ALIAS, HOST)], hostname=ALIAS),
        ]) as exchange:
            with self.assertRaises(tunnel.DNSResponseError):
                tunnel._resolve_ipv4(HOST, VIP, [DNS])
        self.assertEqual(exchange.call_count, 2)

    def test_tcp_receive_eof_and_absolute_timeout(self):
        connection = MagicMock()
        connection.recv.return_value = b""
        with self.assertRaises(tunnel.DNSResponseError):
            tunnel._receive_exact(connection, 2, time.monotonic() + 2)
        with self.assertRaises(TimeoutError):
            tunnel._receive_exact(connection, 2, time.monotonic() - 1)


class HTTPTests(unittest.TestCase):

    def test_hostname_connects_numeric_ip_but_preserves_host_and_verified_sni(self):
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(302, headers={"location": "https://other.example/"})
        transport = httpx.MockTransport(respond)
        with patch.object(tunnel, "_resolve_ipv4", return_value=[REMOTE]) as resolver:
            with patch.object(tunnel.httpx, "HTTPTransport", return_value=transport) as factory:
                with patch.object(socket, "getaddrinfo", side_effect=AssertionError("OS DNS used")):
                    result = tunnel.test_http(f"https://{HOST}:8443/admin?x=1#fragment", VIP, [DNS])
        self.assertEqual(result, {"status_code": 302, "reachable": True})
        resolver.assert_called_once_with(HOST, VIP, [DNS])
        factory.assert_called_once_with(local_address=VIP, retries=0, verify=True, trust_env=False)
        self.assertEqual(len(requests), 1)  # redirect was not followed
        self.assertEqual(requests[0].url.host, REMOTE)
        self.assertEqual(requests[0].headers["Host"], f"{HOST}:8443")
        self.assertEqual(requests[0].extensions["sni_hostname"], HOST)
        self.assertEqual(requests[0].extensions["timeout"]["connect"], 15)
        self.assertNotIn("fragment", str(requests[0].url))

    def test_numeric_target_does_not_require_or_use_dns(self):
        with patch.object(tunnel, "_resolve_ipv4", side_effect=AssertionError("Unexpected DNS")):
            with patch.object(tunnel.httpx, "HTTPTransport", return_value=httpx.MockTransport(lambda req: httpx.Response(200))):
                self.assertEqual(tunnel.test_http(f"http://{REMOTE}/", VIP, []), {"status_code": 200, "reachable": True})

    def test_tls_can_be_explicitly_ignored_for_private_certificate(self):
        transport = httpx.MockTransport(lambda req: httpx.Response(200))
        with patch.object(tunnel.httpx, "HTTPTransport", return_value=transport) as factory:
            result = tunnel.test_http(f"https://{REMOTE}:6464/login?redir=%2F", VIP, [], verify_tls=False)
        self.assertEqual(result["status_code"], 200)
        factory.assert_called_once_with(local_address=VIP, retries=0, verify=False, trust_env=False)

    def test_diagnostic_does_not_download_response_body(self):
        class DoNotRead(httpx.SyncByteStream):
            def __iter__(self):
                raise AssertionError("Response body was downloaded")
        transport = httpx.MockTransport(lambda req: httpx.Response(200, stream=DoNotRead()))
        with patch.object(tunnel.httpx, "HTTPTransport", return_value=transport):
            self.assertEqual(tunnel.test_http(f"http://{REMOTE}", VIP, []), {"status_code": 200, "reachable": True})

    def test_local_targets_unsafe_urls_and_ipv6_are_rejected_before_http(self):
        targets = ["http://localhost", "http://foo.localhost", "http://127.0.0.1", "http://169.254.1.2",
                   "http://224.0.0.1", "http://0.0.0.0", f"http://{VIP}",
                   "http://[::1]", "file:///etc/passwd", "https://user:secret@remote.example"]
        with patch.object(tunnel.httpx, "HTTPTransport") as factory:
            for url in targets:
                with self.subTest(url=url), self.assertRaises(ValueError):
                    tunnel.test_http(url, VIP, [DNS])
        factory.assert_not_called()

    def test_rebound_ip_is_revalidated_before_http(self):
        with patch.object(tunnel, "_resolve_ipv4", return_value=["127.0.0.1"]):
            with patch.object(tunnel.httpx, "HTTPTransport") as factory:
                with self.assertRaises(ValueError):
                    tunnel.test_http(f"http://{HOST}", VIP, [DNS])
        factory.assert_not_called()

    def test_hostname_requires_tunnel_dns(self):
        with self.assertRaisesRegex(ValueError, "servidores DNS"):
            tunnel.test_http(f"https://{HOST}", VIP, [])

    def test_tls_verification_error_is_propagated_without_insecure_retry(self):
        def refuse(request):
            raise httpx.ConnectError("certificate verify failed", request=request)
        with patch.object(tunnel.httpx, "HTTPTransport", return_value=httpx.MockTransport(refuse)) as factory:
            with self.assertRaises(httpx.ConnectError):
                tunnel.test_http(f"https://{REMOTE}/", VIP, [DNS])
        self.assertEqual(factory.call_count, 1)


if __name__ == "__main__":
    unittest.main()
