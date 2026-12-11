"""The public UI must never expose an unauthenticated gateway control path."""

import asyncio
from contextlib import AsyncExitStack
import json
import unittest

import httpx

from vpn_manager.web import COOKIE_NAME, MAX_REQUEST_BYTES, SESSION_SECONDS, create_app


class LocalClient:
    """ASGI client on one loop; no thread portal or live listening socket."""

    def __init__(self, app, base_url="http://localhost:8080"):
        self.app = app
        self.runner = asyncio.Runner()
        self.stack = AsyncExitStack()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=base_url)

    async def start(self):
        await self.stack.enter_async_context(self.app.router.lifespan_context(self.app))
        await self.stack.enter_async_context(self.client)

    def __enter__(self):
        try:
            self.runner.run(self.start())
        except BaseException:
            self.runner.run(self.stack.aclose())
            self.runner.close()
            raise
        return self

    def __exit__(self, *args):
        try:
            self.runner.run(self.stack.aclose())
        finally:
            self.runner.close()

    @property
    def cookies(self):
        return self.client.cookies

    def get(self, path, **kwargs):
        return self.runner.run(self.client.get(path, **kwargs))

    def post(self, path, **kwargs):
        return self.runner.run(self.client.post(path, **kwargs))

    def put(self, path, **kwargs):
        return self.runner.run(self.client.put(path, **kwargs))

    def delete(self, path, **kwargs):
        return self.runner.run(self.client.delete(path, **kwargs))


class WebTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.now = 1000.0

        def backend(request):
            self.requests.append(request)
            if request.url.path == "/config":
                return httpx.Response(200, json={"gateway": "vpn.example.org", "user": "alice", "password": "backend-secret", "psk": "backend-key"})
            if request.url.path == "/diagnostics":
                return httpx.Response(200, content=b"PK\x03\x04test", headers={"content-type": "application/zip"})
            if request.url.path == "/browser-access":
                return httpx.Response(200, json={"host": "127.0.0.1", "port": 8888, "enabled": True, "ready": False})
            if request.url.path == "/browser-access/credentials":
                return httpx.Response(200, json={"username": "browser", "password": "proxy-secret"})
            if request.url.path == "/wireguard/profile":
                return httpx.Response(200, text="[Interface]\nPrivateKey = test-key\n")
            if request.url.path.startswith("/actions/"):
                return httpx.Response(202, json={"id": "test_job", "state": "queued", "progress": 0})
            return httpx.Response(200, json={"state": "disconnected", "connected": False})

        self.app = create_app(transport=httpx.MockTransport(backend), clock=lambda: self.now)
        self.context = LocalClient(self.app, base_url="http://localhost:8080")
        self.client = self.context.__enter__()
        self.addCleanup(lambda: self.context.__exit__(None, None, None))

    def open_session(self):
        response = self.client.post("/api/session", json={}, headers={"Origin": "http://localhost:8080"})
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["csrf_token"]

    def test_local_session_required_for_reads_actions_and_downloads(self):
        for path in ("/api/config", "/api/status", "/api/logs", "/api/browser-access",
                     "/api/browser-access/credentials", "/api/browser-access/launchers",
                     "/api/wireguard/profile", "/api/diagnostics", "/api/jobs/test_job"):
            with self.subTest(path=path):
                self.assertEqual(401, self.client.get(path).status_code)
        self.assertEqual(401, self.client.post("/api/actions/connect", json={}).status_code)
        self.assertEqual([], self.requests)

    def test_session_cookie_is_http_only_same_site_and_logout_invalidates_it(self):
        csrf = self.open_session()
        self.assertIn(COOKIE_NAME, self.client.cookies)
        session = self.client.get("/api/session")
        self.assertEqual(csrf, session.json()["csrf_token"])
        response = self.client.delete("/api/session", headers={"X-CSRF-Token": csrf})
        self.assertEqual(200, response.status_code)
        self.assertEqual(401, self.client.get("/api/status").status_code)
        cookie = response.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=strict", cookie)

    def test_mutations_require_csrf_and_forward_only_json_payload(self):
        csrf = self.open_session()
        for headers in ({}, {"X-CSRF-Token": "wrong"}):
            response = self.client.put("/api/config", json={"gateway": "vpn.example.org"}, headers=headers)
            self.assertEqual(403, response.status_code)
        response = self.client.post("/api/actions/connect", json={"gateway": "vpn.example.org", "password": "a password"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(202, response.status_code)
        forwarded = self.requests[-1]
        self.assertEqual("/actions/connect", forwarded.url.path)
        self.assertEqual("a password", json.loads(forwarded.content)["password"])
        self.assertNotIn("cookie", forwarded.headers)
        self.assertNotIn("x-csrf-token", forwarded.headers)

    def test_config_response_removes_secrets_even_if_gateway_regresses(self):
        self.open_session()
        response = self.client.get("/api/config")
        self.assertEqual(200, response.status_code)
        self.assertTrue(response.json()["password_saved"])
        self.assertTrue(response.json()["psk_saved"])
        self.assertNotIn("backend-secret", response.text)
        self.assertNotIn("backend-key", response.text)
        self.assertNotIn("password", response.json())
        self.assertEqual("no-store", response.headers["cache-control"])

    def test_cross_origin_and_rebound_host_are_rejected_before_gateway(self):
        self.open_session()
        self.requests.clear()
        for headers in (
            {"Host": "attacker.example:8080"},
            {"Host": "localhost.attacker.example:8080"},
            {"Host": "localhost:8080@attacker.example"},
            {"Origin": "https://attacker.example"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(403, self.client.get("/api/status", headers=headers).status_code)
        self.assertEqual([], self.requests)

    def test_open_session_rejects_cross_origin_even_without_existing_session(self):
        response = self.client.post("/api/session", json={}, headers={"Origin": "http://attacker.example"})
        self.assertEqual(403, response.status_code)
        self.assertNotIn(COOKIE_NAME, self.client.cookies)

    def test_same_origin_accepted_and_session_expires(self):
        self.open_session()
        self.assertEqual(200, self.client.get("/api/status", headers={"Origin": "http://localhost:8080"}).status_code)
        self.now += SESSION_SECONDS + 1
        self.assertEqual(401, self.client.get("/api/status").status_code)

    def test_unknown_operation_is_never_forwarded(self):
        csrf = self.open_session()
        response = self.client.post("/api/actions/exec", json={"command": "id"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(404, response.status_code)
        self.assertEqual([], self.requests)

    def test_downloads_have_fixed_names_and_require_session(self):
        self.open_session()
        for route, name, content in (
            ("/api/browser-access/launchers", "navegador-vpn.zip", b"PK\x03\x04"),
            ("/api/wireguard/profile", "fortivpn.conf", b"[Interface]"),
            ("/api/diagnostics", "diagnostico-vpn.zip", b"PK\x03\x04"),
        ):
            response = self.client.get(route)
            self.assertEqual(200, response.status_code)
            self.assertIn(name, response.headers["content-disposition"])
            self.assertTrue(response.content.startswith(content))
            self.assertEqual("no-store", response.headers["cache-control"])

    def test_proxy_password_requires_an_explicit_authenticated_request(self):
        self.open_session()
        self.assertNotIn("password", self.client.get("/api/browser-access").json())
        self.assertEqual(200, self.client.get("/api/browser-access/launchers").status_code)
        self.assertNotIn("/browser-access/credentials", [r.url.path for r in self.requests])
        result = self.client.get("/api/browser-access/credentials")
        self.assertEqual({"username": "browser", "password": "proxy-secret"}, result.json())
        self.assertEqual("no-store", result.headers["cache-control"])

    def test_local_session_is_idempotent_and_rejects_cross_site_form_encodings(self):
        self.assertEqual(401, self.client.get("/api/session").status_code)
        self.assertEqual(415, self.client.post("/api/session", data={"request": "{}"}).status_code)
        self.assertEqual(400, self.client.post("/api/session", json={"unneeded": True}).status_code)
        csrf = self.open_session()
        cookie = self.client.cookies.get(COOKIE_NAME)
        self.assertEqual(csrf, self.open_session())
        self.assertEqual(cookie, self.client.cookies.get(COOKIE_NAME))

    def test_request_size_and_json_errors_are_safe(self):
        csrf = self.open_session()
        response = self.client.post("/api/config/import", content=b"x" * (MAX_REQUEST_BYTES + 1), headers={"X-CSRF-Token": csrf})
        self.assertEqual(413, response.status_code)
        response = self.client.post("/api/actions/connect", content=b"{invalid private payload", headers={"X-CSRF-Token": csrf})
        self.assertEqual(400, response.status_code)
        self.assertNotIn("private payload", response.text)
        self.assertEqual([], self.requests)

    def test_import_wrapper_is_forwarded_without_changing_secrets(self):
        csrf = self.open_session()
        document = 'VPN_PASSWORD="space and # symbol"\nVPN_PSK=key\n'
        response = self.client.post("/api/config/import", json={"format": "env", "content": document}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(200, response.status_code)
        self.assertEqual(document, json.loads(self.requests[-1].content)["content"])

    def test_gateway_unavailable_returns_service_error_without_internal_details(self):
        async def unavailable(request):
            raise httpx.ConnectError("/private/socket/path secret", request=request)

        app = create_app(transport=httpx.MockTransport(unavailable))
        with LocalClient(app, base_url="http://127.0.0.1:8080") as client:
            response = client.post("/api/session", json={})
            self.assertEqual(200, response.status_code)
            response = client.get("/api/status")
            self.assertEqual(503, response.status_code)
            self.assertNotIn("private/socket", response.text)

    def test_static_shell_has_no_inline_script_or_external_dependency(self):
        response = self.client.get("/")
        self.assertEqual(200, response.status_code)
        self.assertIn('lang="pt-BR"', response.text)
        self.assertNotIn('id="login-form"', response.text)
        self.assertIn('/static/app.js', response.text)
        self.assertNotIn("onclick=", response.text)
        self.assertNotIn("unsafe-inline", response.headers["content-security-policy"])
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        self.assertEqual(200, self.client.get("/static/app.js").status_code)

if __name__ == "__main__":
    unittest.main()
