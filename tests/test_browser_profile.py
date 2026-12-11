import io
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

from vpn_manager.browser_profile import launcher_bundle


class BrowserLauncherTests(unittest.TestCase):
    def test_linux_launcher_passes_private_profile_and_one_fixed_proxy_to_chromium(self):
        # Exercise the downloaded script with a fake browser so CI needs no desktop.
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            with zipfile.ZipFile(io.BytesIO(launcher_bundle(8912, 8092))) as bundle:
                launcher = bundle.extract("Navegador-VPN-Linux.sh", work)
            browser = work / "google-chrome"
            browser.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            browser.chmod(0o755)
            data_dir = work / "profile with spaces"
            run = subprocess.run(
                ["/bin/sh", launcher],
                env={"PATH": str(work), "XDG_DATA_HOME": str(data_dir), "HOME": directory},
                capture_output=True, check=True, text=True,
            )
            args = run.stdout.splitlines()
            self.assertIn(f"--user-data-dir={data_dir}/FortiClientVPN/Browser-8912", args)
            self.assertIn("--proxy-server=http://127.0.0.1:8912", args)
            self.assertIn("--proxy-bypass-list=<-loopback>;http://127.0.0.1:8092", args)
            self.assertIn("--host-resolver-rules=MAP * ^NOTFOUND, EXCLUDE 127.0.0.1", args)
            self.assertIn("--ignore-certificate-errors", args)
            self.assertIn("--force-webrtc-ip-handling-policy=disable_non_proxied_udp", args)
            self.assertIn("--disable-quic", args)
            self.assertEqual("http://127.0.0.1:8092", args[-1])

    def test_bundle_rejects_untrusted_port_text(self):
        for port in (-1, 0, 65536, True, "8888 & echo BAD"):
            with self.subTest(port=port), self.assertRaises(ValueError):
                launcher_bundle(port, 8080)
            with self.subTest(port=port), self.assertRaises(ValueError):
                launcher_bundle(8888, port)

    def test_bundle_ships_native_scripts_and_posix_execution_modes(self):
        with zipfile.ZipFile(io.BytesIO(launcher_bundle(8891, 8082))) as bundle:
            for name in ("Navegador-VPN-Windows.cmd", "Navegador-VPN-macOS.command", "Navegador-VPN-Linux.sh"):
                with self.subTest(name=name):
                    entry = bundle.getinfo(name)
                    script = bundle.read(name)
                    self.assertIn(b"--proxy-server=http://127.0.0.1:8891", script)
                    if name.endswith(".cmd"):
                        self.assertIn(b"\r\n", script)
                    else:
                        self.assertTrue(entry.external_attr >> 16 & 0o100)
                        subprocess.run(["/bin/sh", "-n"], input=script, check=True)
