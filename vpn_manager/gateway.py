"""Private gateway API, served exclusively over a group-restricted Unix socket."""

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import socket

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
import uvicorn

from .manager import BusyError, Manager


def create_app(manager: Manager | None = None, *, start_runtime=True):
    controller = manager

    @asynccontextmanager
    async def lifespan(app):
        nonlocal controller
        if controller is None:
            controller = Manager(Path(os.environ.get("STATE_DIR", "/var/lib/vpn-manager")))
        app.state.manager = controller
        try:
            if start_runtime:
                controller.start()
            yield
        finally:
            controller.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    if controller is not None:
        app.state.manager = controller

    @app.middleware("http")
    async def limits(request, call_next):
        # Bound requests before JSON decoding, including chunked bodies.
        body = await request.body()
        if len(body) > 65536:
            return JSONResponse({"detail": "Configuração excede 64 KiB."}, status_code=413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(BusyError)
    async def busy(request, error):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(ValidationError)
    async def invalid_settings(request, error):
        return JSONResponse({"detail": "Configuração inválida. Revise os campos informados."}, status_code=422)

    @app.exception_handler(ValueError)
    async def invalid_value(request, error):
        return JSONResponse({"detail": str(error)}, status_code=422)

    async def read_json(request):
        try:
            data = await request.json()
        except json.JSONDecodeError:
            raise HTTPException(422, "JSON inválido.") from None
        if not isinstance(data, dict):
            raise HTTPException(422, "Informe um objeto JSON.")
        return data

    @app.get("/healthz")
    def health():
        ok = app.state.manager.healthy()
        return JSONResponse({"status": "ok" if ok else "error"}, status_code=200 if ok else 503)

    @app.get("/readyz")
    def ready():
        ok = app.state.manager.network.ready
        return JSONResponse({"ready": ok}, status_code=200 if ok else 503)

    @app.get("/status")
    def status():
        return app.state.manager.status()

    @app.get("/config")
    def config():
        return app.state.manager.store.public()

    @app.put("/config")
    async def update_config(request: Request):
        return app.state.manager.update_config(await read_json(request))

    @app.delete("/config")
    def clear_config():
        return app.state.manager.clear_config()

    @app.post("/config/import")
    async def import_config(request: Request):
        return app.state.manager.import_config(await read_json(request))

    @app.post("/actions/{operation}", status_code=202)
    async def action(operation: str, request: Request):
        data = await read_json(request) if await request.body() else {}
        # Accept the form's direct patch or an explicit settings wrapper.
        return app.state.manager.submit(operation, data.get("settings", data))

    @app.get("/jobs/{identifier}")
    def job(identifier: str):
        result = app.state.manager.jobs.get(identifier)
        if result is None:
            raise HTTPException(404, "Operação não encontrada.")
        return result

    @app.get("/logs")
    def logs():
        manager = app.state.manager
        return {"lines": manager.logs_snapshot()}

    @app.get("/browser-access")
    def browser_access():
        return app.state.manager.proxy_info()

    @app.get("/browser-access/credentials")
    def browser_credentials():
        return app.state.manager.proxy_credentials()

    @app.get("/wireguard/profile")
    def wireguard_profile():
        return Response(app.state.manager.wireguard_profile(), media_type="text/plain",
                        headers={"Content-Disposition": 'attachment; filename="fortivpn.conf"'})

    @app.get("/diagnostics")
    def diagnostics():
        return Response(app.state.manager.diagnostics(), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="diagnostico-vpn.zip"'})

    return app


def main():
    os.umask(0o077)
    path = Path(os.environ.get("CONTROL_SOCKET", "/run/vpn-control/control.sock"))
    if path.exists() or path.is_socket():
        if not path.is_socket():
            raise RuntimeError("O caminho de controle está ocupado por outro arquivo.")
        path.unlink()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        os.chmod(path, 0o660)
        listener.listen(128)
        config = uvicorn.Config(create_app(), log_level="warning", proxy_headers=False,
                                access_log=False, timeout_graceful_shutdown=20)
        server = uvicorn.Server(config)
        server.run(sockets=[listener])
    path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
