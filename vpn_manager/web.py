"""Loopback-only administration UI. Network privileges stay in the gateway."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import time
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .browser_profile import launcher_bundle

COOKIE_NAME = "vpn_session"
SESSION_SECONDS = 8 * 60 * 60
MAX_LOCAL_SESSIONS = 256
MAX_REQUEST_BYTES = 64 * 1024
STATIC_DIR = Path(__file__).with_name("static")
SAFE_JOB_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


@dataclass
class Session:
    csrf: str
    expires: float


class LocalRequestGuard:
    """Reject browser cross-origin requests and bound request bodies before parsing."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        host = headers.get(b"host", b"").decode("latin-1")
        try:
            parsed = urlsplit("http://" + host)
            valid_host = (
                parsed.hostname in {"localhost", "127.0.0.1", "::1"}
                and parsed.username is None
                and parsed.password is None
                and not parsed.path
                and not parsed.query
                and not parsed.fragment
            )
            _ = parsed.port
        except ValueError:
            valid_host = False
        origin = headers.get(b"origin", b"").decode("latin-1")
        expected_origin = scope.get("scheme", "http") + "://" + host
        if (
            not valid_host
            or (origin and origin != expected_origin)
            or headers.get(b"sec-fetch-site") == b"cross-site"
        ):
            response = JSONResponse({"detail": "Origem não permitida."}, status_code=403)
            await response(scope, receive, send)
            return
        body = bytearray()
        if scope["method"] in {"POST", "PUT", "PATCH", "DELETE"}:
            while True:
                event = await receive()
                if event["type"] == "http.disconnect":
                    return
                body.extend(event.get("body", b""))
                if len(body) > MAX_REQUEST_BYTES:
                    response = JSONResponse({"detail": "Requisição muito grande."}, status_code=413)
                    await response(scope, receive, send)
                    return
                if not event.get("more_body", False):
                    break
            delivered = False

            async def replay() -> dict:
                nonlocal delivered
                if delivered:
                    return await receive()
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            await self.app(scope, replay, send)
        else:
            await self.app(scope, receive, send)


def create_app(
    socket_path: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    sessions: dict[str, Session] = {}

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        selected_transport = transport or httpx.AsyncHTTPTransport(
            uds=socket_path or os.environ.get("CONTROL_SOCKET", "/run/vpn-control/control.sock")
        )
        async with httpx.AsyncClient(
            transport=selected_transport,
            base_url="http://gateway",
            timeout=httpx.Timeout(30.0, connect=5.0),
            follow_redirects=False,
            trust_env=False,
        ) as gateway:
            application.state.gateway = gateway
            yield
        sessions.clear()

    application = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    application.add_middleware(LocalRequestGuard)

    @application.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'"
        )
        return response

    def require_session(request: Request, *, mutation: bool = False) -> Session:
        session_id = request.cookies.get(COOKIE_NAME, "")
        session = sessions.get(session_id)
        if session is None or session.expires <= clock():
            sessions.pop(session_id, None)
            raise HTTPException(status_code=401, detail="A sessão local precisa ser iniciada.")
        if mutation and not hmac.compare_digest(request.headers.get("X-CSRF-Token", "").encode(), session.csrf.encode()):
            raise HTTPException(status_code=403, detail="Recarregue o painel e tente novamente.")
        return session

    async def json_object(request: Request) -> dict:
        try:
            data = await request.json()
        except (ValueError, UnicodeError):
            raise HTTPException(status_code=400, detail="JSON inválido.") from None
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="Informe um objeto JSON.")
        return data

    @application.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @application.post("/api/session")
    async def open_session(request: Request) -> Response:
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Use application/json para iniciar a sessão local.")
        if await json_object(request):
            raise HTTPException(400, "A abertura da sessão requer um objeto JSON vazio.")
        now = clock()
        current = sessions.get(request.cookies.get(COOKIE_NAME, ""))
        if current is not None and current.expires > now:
            return JSONResponse({"authenticated": True, "csrf_token": current.csrf})
        for key, value in list(sessions.items()):
            if value.expires <= now:
                sessions.pop(key, None)
        if len(sessions) >= MAX_LOCAL_SESSIONS:
            sessions.pop(next(iter(sessions)))
        session_id = secrets.token_urlsafe(32)
        session = Session(secrets.token_urlsafe(32), now + SESSION_SECONDS)
        sessions[session_id] = session
        response = JSONResponse({"authenticated": True, "csrf_token": session.csrf})
        response.set_cookie(
            COOKIE_NAME,
            session_id,
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
            path="/",
        )
        return response

    @application.get("/api/session")
    async def session_info(request: Request) -> dict:
        session = require_session(request)
        return {"authenticated": True, "csrf_token": session.csrf}

    @application.delete("/api/session")
    async def logout(request: Request) -> Response:
        require_session(request, mutation=True)
        sessions.pop(request.cookies.get(COOKIE_NAME, ""), None)
        response = JSONResponse({"authenticated": False})
        response.delete_cookie(COOKIE_NAME, path="/", samesite="strict", httponly=True)
        return response

    async def proxy(request: Request, path: str) -> Response:
        mutation = request.method not in {"GET", "HEAD"}
        require_session(request, mutation=mutation)
        kwargs: dict[str, Any] = {}
        if mutation:
            body = await request.body()
            if body:
                kwargs["json"] = await json_object(request)
        try:
            upstream = await request.app.state.gateway.request(request.method, path, **kwargs)
        except (httpx.HTTPError, asyncio.TimeoutError):
            raise HTTPException(
                status_code=503,
                detail="O serviço VPN está indisponível. Verifique os containers e tente novamente.",
            ) from None
        # Never return stored VPN credentials, even if a future gateway regresses.
        content = upstream.content
        if path == "/config" and request.method == "GET" and upstream.is_success:
            try:
                public_config = upstream.json()
                if not isinstance(public_config, dict):
                    raise ValueError
                for key in ("password", "psk"):
                    secret = public_config.pop(key, None)
                    public_config.setdefault(key + "_saved", bool(secret))
                content = json.dumps(public_config, ensure_ascii=False).encode()
            except (ValueError, TypeError):
                raise HTTPException(status_code=502, detail="Resposta inválida do serviço VPN.") from None
        response_headers = {}
        content_type = upstream.headers.get("content-type", "application/json")
        response_headers["Content-Type"] = content_type
        if upstream.is_success and path == "/diagnostics":
            response_headers["Content-Disposition"] = 'attachment; filename="diagnostico-vpn.zip"'
        if upstream.is_success and path == "/wireguard/profile":
            response_headers["Content-Disposition"] = 'attachment; filename="fortivpn.conf"'
        return Response(content=content, status_code=upstream.status_code, headers=response_headers)

    @application.api_route("/api/config", methods=["GET", "PUT", "DELETE"])
    async def config(request: Request) -> Response:
        return await proxy(request, "/config")

    @application.post("/api/config/import")
    async def import_config(request: Request) -> Response:
        return await proxy(request, "/config/import")

    @application.get("/api/status")
    async def status(request: Request) -> Response:
        return await proxy(request, "/status")

    @application.get("/api/logs")
    async def logs(request: Request) -> Response:
        return await proxy(request, "/logs")

    @application.post("/api/actions/{operation}")
    async def action(operation: str, request: Request) -> Response:
        if operation not in {"connect", "disconnect", "probe", "http-test"}:
            raise HTTPException(status_code=404, detail="Ação desconhecida.")
        return await proxy(request, "/actions/" + operation)

    @application.get("/api/jobs/{job_id}")
    async def job(job_id: str, request: Request) -> Response:
        if not SAFE_JOB_ID.fullmatch(job_id):
            raise HTTPException(status_code=404, detail="Operação desconhecida.")
        return await proxy(request, "/jobs/" + job_id)

    @application.get("/api/browser-access")
    async def browser_access(request: Request) -> Response:
        return await proxy(request, "/browser-access")

    @application.get("/api/browser-access/credentials")
    async def browser_credentials(request: Request) -> Response:
        return await proxy(request, "/browser-access/credentials")

    @application.get("/api/browser-access/launchers")
    async def browser_launchers(request: Request) -> Response:
        metadata = await proxy(request, "/browser-access")
        if metadata.status_code != 200:
            return metadata
        try:
            port = json.loads(metadata.body)["port"]
            bundle = launcher_bundle(port, int(os.environ.get("PUBLIC_PORT", "8080")))
        except (KeyError, TypeError, ValueError):
            raise HTTPException(502, "Porta inválida na configuração do navegador VPN.") from None
        return Response(bundle, media_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="navegador-vpn.zip"'
        })

    @application.get("/api/wireguard/profile")
    async def wireguard_profile(request: Request) -> Response:
        return await proxy(request, "/wireguard/profile")

    @application.get("/api/diagnostics")
    async def diagnostics(request: Request) -> Response:
        return await proxy(request, "/diagnostics")

    @application.get("/", include_in_schema=False)
    async def index() -> Response:
        return FileResponse(STATIC_DIR / "index.html")

    @application.get("/license", include_in_schema=False)
    async def license_notice() -> Response:
        return FileResponse(STATIC_DIR.parent.parent / "LICENSE", media_type="text/plain")

    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    return application


def main() -> None:
    import uvicorn

    uvicorn.run(create_app(), host="0.0.0.0", port=8080, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
