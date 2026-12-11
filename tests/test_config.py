"""Regressões do código real de configuração, sem tocar na rede do host."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from vpn_manager.config import ConfigStore, VpnSettings, build_connection
from vpn_manager.profiles import CRYPTO_PROFILES, PROBE_CANDIDATES, map_engine_error, scrub_secrets


def complete(**updates):
    return VpnSettings(gateway="vpn.example.org", user="empresa\\usuario", password=' senha "\\ segura ',
                       psk=' chave "\\ segura ', **updates)


class SettingsTests(unittest.TestCase):
    def test_empty_form_can_load_but_cannot_connect(self):
        self.assertEqual(VpnSettings().gateway, "")
        with self.assertRaisesRegex(ValueError, "gateway, usuário, senha, PSK"):
            VpnSettings().validate_connect()

    def test_vip_normalization_and_dynamic(self):
        self.assertEqual(VpnSettings(virtual_ip="10.64.4.10/32").virtual_ip, "10.64.4.10")
        self.assertEqual(VpnSettings(virtual_ip="0.0.0.0/32").virtual_ip, "0.0.0.0")
        self.assertEqual(VpnSettings().virtual_ip, "0.0.0.0")
        for value in ("10.64.4.10/24", "::", "1.2.3.999", "127.0.0.1", "239.0.0.1"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                VpnSettings(virtual_ip=value)

    def test_documentation_gateway_is_not_a_real_default(self):
        for value in ("192.0.2.1", "198.51.100.250", "203.0.113.11"):
            with self.subTest(value=value), self.assertRaisesRegex(ValidationError, "faixa de exemplo"):
                VpnSettings(gateway=value)

    def test_hostname_and_ipv4_gateway(self):
        self.assertEqual(VpnSettings(gateway=" VPN.Example.ORG. ").gateway, "vpn.example.org")
        self.assertEqual(VpnSettings(gateway="10.55.1.100").gateway, "10.55.1.100")
        self.assertEqual(VpnSettings(gateway="vpn").gateway, "vpn")
        for value in ("vpn.org:500", "https://vpn.org", "vpn.org } include /etc/passwd {", "999.1.1.1", "::1"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                VpnSettings(gateway=value)

    def test_controls_and_directives_rejected(self):
        for field, value in (
            ("gateway", "vpn.org\ninclude /tmp/attack"),
            ("password", "SECRET\nDIRECTIVE"),
            ("psk", "KEY\x00TAIL"),
            ("user", "user\rsecret"),
            ("ike_proposals", "aes256 } include /etc/secret {"),
            ("esp_proposals", "aes256,,aes128"),
            ("dpd_delay", "5s;command"),
        ):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                VpnSettings(**{field: value})

    def test_secret_values_not_in_repr_or_validation_message(self):
        settings = complete()
        self.assertNotIn(settings.password, repr(settings))
        self.assertNotIn(settings.psk, repr(settings))
        secret = "VERY_PRIVATE\nVALUE"
        with self.assertRaises(ValidationError) as caught:
            VpnSettings(password=secret)
        self.assertNotIn("VERY_PRIVATE", str(caught.exception))

    def test_bool_and_numeric_fields_are_strict(self):
        for data in ({"save_credentials": "false"}, {"ike_lifetime": "86400"}, {"charon_loglevel": 4}):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                VpnSettings(**data)

    def test_dns_and_network_canonicalization(self):
        settings = VpnSettings(remote_ts="10.20.1.3/16, 172.16.0.0/12,10.20.0.0/16",
                               dns_servers=["10.20.0.53", "10.20.0.53", "10.20.0.54"])
        self.assertEqual(settings.remote_ts, "10.20.0.0/16,172.16.0.0/12")
        self.assertEqual(settings.dns_servers, ["10.20.0.53", "10.20.0.54"])
        for value in ("localhost", "0.0.0.0", "::1", "10.0.0.1\nserver=evil"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                VpnSettings(dns_servers=[value])

    def test_fortios_link_cannot_contain_credentials_or_script(self):
        self.assertEqual(VpnSettings(fortios_url="https://10.0.0.1:8443/").fortios_url, "https://10.0.0.1:8443/")
        for value in ("javascript:alert(1)", "file:///etc/passwd", "https://user:secret@vpn.org", "https://vpn.org\\@evil.org"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                VpnSettings(fortios_url=value)

    def test_unknown_fields_are_rejected(self):
        with self.assertRaises(ValidationError):
            VpnSettings(engine="windows")


class ConnectionTests(unittest.TestCase):
    def test_payload_uses_real_vici_sections_and_secret_free_config(self):
        settings = complete(virtual_ip="10.64.4.10/32")
        result = build_connection(settings, "10.55.1.100")
        self.assertEqual(list(result), ["forticlient"])
        conn = result["forticlient"]
        child = conn["children"]["forticlient"]
        self.assertEqual(conn["remote_addrs"], ["10.55.1.100"])
        self.assertEqual(conn["vips"], ["10.64.4.10"])
        self.assertEqual(child["local_ts"], ["dynamic"])
        self.assertEqual(child["remote_ts"], ["0.0.0.0/0"])
        self.assertEqual((child["if_id_in"], child["if_id_out"]), ("42", "42"))
        self.assertEqual(child["updown"], "/usr/local/bin/python -m vpn_manager.updown")
        self.assertNotIn("start_action", child)
        self.assertNotIn(settings.password, repr(result))
        self.assertNotIn(settings.psk, repr(result))

    def test_identities_are_protocol_values_not_text_directives(self):
        # VICI length-prefixes string values; no shell/config interpolation occurs.
        settings = complete(local_id='name " } include /tmp/x {', eap_identity="corp\\name")
        conn = build_connection(settings, "10.55.1.100")["forticlient"]
        self.assertEqual(conn["local"]["id"], settings.local_id)
        self.assertEqual(conn["local"]["eap_id"], settings.eap_identity)

    def test_crypto_profiles_keep_complete_dh_groups(self):
        self.assertEqual(set(CRYPTO_PROFILES), {"auto", "high", "standard", "modern", "legacy"})
        self.assertGreater(len(PROBE_CANDIDATES), 4)
        for profile in CRYPTO_PROFILES:
            with self.subTest(profile=profile):
                child = build_connection(complete(crypto_profile=profile), "10.55.1.100")["forticlient"]["children"]["forticlient"]
                self.assertFalse(any("modp8192-modp8192" in item for item in child["esp_proposals"]))
                self.assertEqual(child["esp_proposals"], [p.strip() for p in CRYPTO_PROFILES[profile]["esp"].split(",")])

    def test_manual_proposals_take_precedence_and_do_not_get_suffix(self):
        conn = build_connection(complete(ike_proposals="aes256-sha256-modp2048",
                                         esp_proposals="aes256-sha256-modp4096"), "10.55.1.100")["forticlient"]
        self.assertEqual(conn["proposals"], ["aes256-sha256-modp2048"])
        self.assertEqual(conn["children"]["forticlient"]["esp_proposals"], ["aes256-sha256-modp4096"])

    def test_invalid_connection_name_cannot_add_sections(self):
        for value in ("bad.name", "x }", "", "x\n"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                build_connection(complete(), "10.55.1.100", value)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "state" / "config.json"
        self.store = ConfigStore(self.path)

    def test_missing_config_does_not_require_credentials(self):
        self.assertEqual(self.store.load(), VpnSettings())

    def test_write_is_private_and_atomic_from_first_byte(self):
        self.store.save(complete())
        original_replace = os.replace
        checked = []

        def inspect_before_replace(source, target):
            checked.append(True)
            self.assertEqual(stat.S_IMODE(os.stat(source).st_mode), 0o600)
            self.assertEqual(json.loads(self.path.read_text())["user"], "empresa\\usuario")
            original_replace(source, target)

        with patch("vpn_manager.config.os.replace", side_effect=inspect_before_replace):
            self.store.update({"user": "other"})
        self.assertTrue(checked)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        self.assertEqual(ConfigStore(self.path).load().user, "other")

    def test_failure_does_not_replace_old_file_or_memory(self):
        self.store.save(complete())
        before = self.path.read_bytes()
        with patch("vpn_manager.config.os.replace", side_effect=OSError("failed")):
            with self.assertRaises(OSError):
                self.store.update({"user": "not-committed"})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.get().user, "empresa\\usuario")
        self.assertEqual(list(self.path.parent.glob(".config-*.tmp")), [])

    def test_do_not_save_secrets_keeps_only_session_memory(self):
        settings = complete(save_credentials=False)
        self.store.save(settings)
        self.assertNotIn(settings.password, self.path.read_text())
        self.assertNotIn(settings.psk, self.path.read_text())
        self.assertEqual(self.store.get().password, settings.password)
        self.store.update({"user": "another"})
        self.assertEqual(self.store.get().password, settings.password)
        reloaded = ConfigStore(self.path).load()
        self.assertEqual((reloaded.password, reloaded.psk), ("", ""))

    def test_switching_save_off_removes_previously_persisted_secrets(self):
        settings = complete()
        self.store.save(settings)
        self.store.update({"save_credentials": False})
        self.assertNotIn(settings.password, self.path.read_text())
        self.assertEqual(self.store.get().password, settings.password)

    def test_public_config_does_not_disclose_secrets(self):
        self.store.save(complete())
        public = self.store.public()
        self.assertNotIn("password", public)
        self.assertNotIn("psk", public)
        self.assertTrue(public["password_saved"])
        self.assertTrue(public["psk_saved"])
        self.store.update({"password": ""})
        self.assertFalse(self.store.public()["password_saved"])
        self.assertTrue(self.store.public()["psk_saved"])

    def test_get_returns_a_copy(self):
        self.store.save(complete())
        copy = self.store.get()
        copy.user = "uncommitted"
        self.assertNotEqual(copy.user, self.store.get().user)

    def test_symlink_configuration_cannot_overwrite_target(self):
        self.path.parent.mkdir()
        target = Path(self.directory.name) / "keep"
        target.write_text("original")
        self.path.symlink_to(target)
        for operation in (self.store.load, lambda: self.store.save(complete()), self.store.clear):
            with self.subTest(operation=operation), self.assertRaisesRegex(ValueError, "simbólicos"):
                operation()
        self.assertEqual(target.read_text(), "original")

    def test_parent_symlink_is_rejected(self):
        target = Path(self.directory.name) / "other"
        target.mkdir()
        self.path.parent.symlink_to(target, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.store.save(complete())
        self.assertFalse((target / "config.json").exists())

    def test_corrupt_or_unexpected_configuration_is_not_silently_ignored(self):
        self.path.parent.mkdir()
        for value in ("{invalid", "[]", '{"password":"PRIVATE", "gateway":"x\\ny"}'):
            self.path.write_text(value)
            with self.subTest(value=value), self.assertRaises(ValueError) as caught:
                self.store.load()
            self.assertNotIn("PRIVATE", str(caught.exception))

    def test_clear_removes_memory_and_disk(self):
        self.store.save(complete())
        self.store.clear()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.store.get(), VpnSettings())

    def test_gui_import_discards_native_only_fields(self):
        result = self.store.import_legacy({"gateway": "vpn.example.org", "user": "alice", "password": "pass",
                                          "psk": "key", "engine": "windows", "custom_local_ip": "10.1.1.1",
                                          "restore_ikext_on_exit": True, "vip_strategy": "none"})
        self.assertEqual(result.gateway, "vpn.example.org")
        self.assertFalse(hasattr(result, "engine"))
        self.assertEqual(result.virtual_ip, "0.0.0.0")

    def test_env_import_converts_types_without_evaluating_shell(self):
        result = self.store.import_legacy({"VPN_GATEWAY": "vpn.example.org", "VPN_USER": "alice",
                                          "VPN_PASSWORD": "$(touch /tmp/should-not-exist)", "VPN_PSK": "key",
                                          "VPN_MOBIKE": "no", "VPN_IKE_LIFETIME": "86400",
                                          "VPN_DNS_SERVERS": "10.1.0.53,10.1.0.54", "VPN_VIRTUAL_IP": "10.1.1.1/32"})
        self.assertEqual(result.password, "$(touch /tmp/should-not-exist)")
        self.assertFalse(result.mobike)
        self.assertEqual(result.dns_servers, ["10.1.0.53", "10.1.0.54"])
        self.assertEqual(result.virtual_ip, "10.1.1.1")

    def test_env_dh_suffix_applies_once_only_when_explicit(self):
        result = self.store.import_legacy({"VPN_ESP_PROPOSALS": "aes256-sha256,aes128-sha256-modp4096",
                                          "VPN_ESP_DH_GROUP": "modp8192"})
        self.assertEqual(result.esp_proposals, "aes256-sha256-modp8192,aes128-sha256-modp4096")

    def test_env_import_preserves_the_old_container_default_dh_group(self):
        result = self.store.import_legacy({"VPN_ESP_PROPOSALS": "aes256-sha256,aes128-sha256-modp4096"})
        self.assertEqual(result.esp_proposals, "aes256-sha256-modp8192,aes128-sha256-modp4096")

    def test_import_without_portable_fields_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Nenhuma configuração"):
            self.store.import_legacy({"WEB_ADMIN_PASSWORD": "PRIVATE", "engine": "windows"})
        self.assertFalse(self.path.exists())

    def test_dpapi_cannot_be_treated_as_plaintext_password(self):
        with self.assertRaisesRegex(ValueError, "DPAPI"):
            self.store.import_legacy({"password": "DPAPI:PRIVATE"})
        self.assertFalse(self.path.exists())


class ErrorPrivacyTests(unittest.TestCase):
    def test_engine_errors_never_echo_raw_unknown_output(self):
        for output in ("fatal: PRIVATE secret", "PSK PRIVATE missing", "AUTHENTICATION_FAILED PRIVATE"):
            with self.subTest(output=output):
                self.assertNotIn("PRIVATE", map_engine_error(output))

    def test_redaction_of_known_values_and_config_secret_lines(self):
        result = scrub_secrets('ordinary PRIVATE text\nsecret = "other"\npsk: third\nprivate_key=key', ["PRIVATE"])
        for value in ("PRIVATE", '"other"', "third", "=key"):
            self.assertNotIn(value, result)
        self.assertIn("***REDACTED***", result)


if __name__ == "__main__":
    unittest.main()
