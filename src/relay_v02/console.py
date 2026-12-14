"""Stage A loopback-only Console. No inference or direct WorldBody access."""

import asyncio
import fcntl
import os
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from .backup import RESTORE_MARKER
from .control import INSPECTIONS, ask

ASSETS = Path(__file__).with_name("console_assets")


def app_for(root, config, port):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if port == 80:
        hosts |= {"127.0.0.1", "localhost"}
    processes = []
    start_lock = asyncio.Lock()

    async def call(socket, op, **params):
        try:
            return await ask(root / socket, op, **params)
        except (OSError, TimeoutError, ValueError):
            return None

    last_exit = None

    def lock_is_held():
        try:
            fd = os.open(root / "self.lock", os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            return True  # Cannot establish that a stopped individual can be started.
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except OSError:
            return True
        finally:
            os.close(fd)

    async def status():
        nonlocal last_exit
        for process in list(processes):
            code = process.poll()
            if code is not None:
                last_exit = code
                processes.remove(process)
        if (root / RESTORE_MARKER).exists():
            return dict(status="RESTORE_INCOMPLETE")
        manager = await call("launcher.sock", "status")
        runtime = await call("runtime.sock", "status")
        if manager:
            if runtime and manager.get("session_id") == runtime.get("session_id"):
                return dict(manager, **{k: v for k, v in runtime.items() if k != "status"})
            return manager
        if processes:
            return dict(status="STARTING")
        if not (root / "self.json").is_file():
            return dict(status="NOT_CREATED")
        if lock_is_held():
            return dict(status="UNAVAILABLE")
        return dict(status="STOPPED", last_exit=last_exit)

    @app.middleware("http")
    async def local_only(request, call_next):
        host = request.headers.get("host")
        if host not in hosts:
            return JSONResponse({"status": "REJECTED", "reason": "HOST"}, status_code=403)
        if request.method == "POST":
            if (
                request.headers.get("origin") != f"http://{host}"
                or request.headers.get("x-relay-console") != "manage"
                or request.headers.get("content-type") != "application/json"
            ):
                return JSONResponse({"status": "REJECTED", "reason": "ORIGIN"}, status_code=403)
            body = bytearray()
            try:
                async with asyncio.timeout(2):
                    async for chunk in request.stream():
                        if len(body) + len(chunk) > 32:
                            return JSONResponse({"status": "REJECTED"}, status_code=413)
                        body += chunk
            except TimeoutError:
                return JSONResponse({"status": "REJECTED"}, status_code=408)
            if body.strip() != b"{}":
                return JSONResponse({"status": "REJECTED"}, status_code=400)
        reply = await call_next(request)
        reply.headers["Cache-Control"] = "no-store"
        reply.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        reply.headers["X-Content-Type-Options"] = "nosniff"
        return reply

    @app.get("/")
    async def home():
        return FileResponse(ASSETS / "index.html")

    @app.get("/assets/{name}")
    async def asset(name: str):
        if name not in ("console.js", "console.css"):
            return JSONResponse({}, status_code=404)
        return FileResponse(ASSETS / name)

    @app.get("/api/self/status")
    async def self_status():
        return await status()

    @app.get("/api/self/inspect/{target}")
    async def inspection(target: str, request: Request):
        if target not in INSPECTIONS:
            return JSONResponse({}, status_code=404)
        params = dict(request.query_params)
        try:
            for key in ("after", "revision"):
                if key in params:
                    if (
                        not 1 <= len(params[key]) <= 16
                        or not params[key].isascii()
                        or not params[key].isdigit()
                    ):
                        raise ValueError
                    params[key] = int(params[key])
            if "prompt" in params:
                if params["prompt"] not in ("true", "false"):
                    raise ValueError
                params["prompt"] = params["prompt"] == "true"
            if "op" in params or "target" in params:
                raise ValueError
        except ValueError:
            return JSONResponse({"status": "REJECTED"}, status_code=400)
        data = await call("runtime.sock", "inspect", target=target, **params)
        return data or await status()

    @app.post("/api/self/{operation}")
    async def manage(operation: str):
        if operation == "start":
            async with start_lock:
                state = (await status())["status"]
                if state != "STOPPED":
                    return dict(status="REJECTED", reason=state)
                try:
                    process = subprocess.Popen(
                        [sys.executable, "-m", "relay_v02.cli", "start", "--config", str(config)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                except OSError:
                    return dict(status="REJECTED", reason="SPAWN_FAILED")
                processes.append(process)
                return dict(status="ACCEPTED")
        if operation in ("shutdown", "restart"):
            target = "launcher.sock"
        elif operation in ("save", "backup"):
            target = "runtime.sock"
        else:
            return JSONResponse({}, status_code=404)
        result = await call(target, operation)
        return result or dict(status="UNKNOWN", reason="CHECK_STATUS_BEFORE_RETRY")

    return app


def serve_console(root, config, port):
    import uvicorn

    uvicorn.run(
        app_for(root, config, port),
        host="127.0.0.1",
        port=port,
        access_log=False,
        limit_concurrency=32,
    )
