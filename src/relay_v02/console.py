"""Console with a local default and opt-in single-port LAN HTTPS."""

import asyncio
import fcntl
import os
import subprocess
import sys
from pathlib import Path
from types import MethodType

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from .backup import RESTORE_MARKER
from .console_auth import ConsoleSessions, SessionStateError
from .console_chat import FEED_KEY, OracleLine, PaperChat
from .console_login import LOGIN, LOGOUT, ConsoleLogin
from .console_settings import LanEndpoint, require_home_bind, session_store
from .console_studio import (
    STUDIO_PHONE_ASSETS,
    STUDIO_READ_ROUTES,
    STUDIO_ROUTES,
    STUDIO_SPEAKER,
    STUDIO_STAGE,
    install_studio,
    phone_route,
)
from .control import INSPECTIONS, ask, decode_request, inspection_options
from .paper_world import PaperWorld, _AuthorizationRequired
from .studio_presentation import PresentationView

ASSETS = Path(__file__).with_name("console_assets")
WORLD_STATUS = "/api/paper/status"
WORLD_START = "/api/paper/start"
WORLD_STOP = "/api/paper/shutdown"


def _shutdown_confirmation(body):
    # Reuse the strict single-object decoder, including duplicate-field checks.
    fields = decode_request(body + b"\n")
    if (
        fields.keys() != {"confirmation", "confirmed", "players_confirmed"}
        or type(fields["confirmed"]) is not bool
        or type(fields["players_confirmed"]) is not bool
        or type(fields["confirmation"]) is not str or len(fields["confirmation"]) != 32
        or any(c not in "0123456789abcdef" for c in fields["confirmation"])
    ):
        raise ValueError("invalid Paper shutdown confirmation")
    return fields


def app_for(
    root, config, port, *, auth: ConsoleLogin | None = None, lan: LanEndpoint | None = None,
    local_start_only=False, paper_chat: PaperChat | None = None,
    paper_world: PaperWorld | None = None, local_http=False, studio_world=None, studio_stop=None,
    studio_presentation: PresentationView | None = None, studio_phone=False, studio_phone_audio=None,
):
    if type(studio_phone) is not bool:
        raise ValueError("invalid Studio phone option")
    if studio_phone_audio is not None:
        from .studio_audio import PhoneAudioBridge
        if not studio_phone or type(studio_phone_audio) is not PhoneAudioBridge:
            raise ValueError("Studio audio requires the exact private phone view")
    if studio_phone:
        if (studio_world is None or type(lan) is not LanEndpoint or local_http
                or type(auth) is not ConsoleLogin or not auth.secure_cookie
                or not local_start_only or studio_presentation is not None
                or paper_chat is not None or paper_world is not None
                or type(port) is not int or not 1024 <= port <= 65535):
            raise ValueError("Studio phone view requires explicit authenticated private LAN HTTPS")
        require_home_bind(lan.address)
    if auth is not None and not isinstance(auth, ConsoleLogin):
        raise ValueError("invalid Console authentication configuration")
    if local_http and (type(auth) is not ConsoleLogin or lan is not None):
        raise ValueError("local authenticated mode requires local Console authentication")
    if auth is not None and auth.secure_cookie == local_http:
        raise ValueError("invalid authenticated loopback HTTP")
    paper = PaperChat() if paper_chat is None else paper_chat
    if type(paper) is not PaperChat or (lan is not None and paper_chat is not None and not paper.lan):
        raise ValueError("Paper capability not enabled on this Console endpoint")
    if (paper.read is not None or paper.allow_public_send) and auth is None:
        raise ValueError("Paper chat requires an authenticated Console")
    if lan is not None and (auth is None or not isinstance(lan, LanEndpoint)):
        raise ValueError("LAN access requires Console authentication")
    if paper.publish_owned is not None:
        if type(auth) is not ConsoleLogin or type(auth.sessions) is not ConsoleSessions:
            raise ValueError("Owned Paper chat requires the local Console session store")
        bound = paper.publish_owned
        if (
            type(bound) is not MethodType or type(bound.__self__) is not PaperWorld
            or bound.__func__ is not PaperWorld.publish_oracle
            or (paper_world is not None and bound.__self__ is not paper_world)
        ):
            raise ValueError("Paper chat and lifecycle must share the exact managed owner")
    if paper_world is not None and (
        type(paper_world) is not PaperWorld or type(auth) is not ConsoleLogin or lan is not None
    ):
        raise ValueError("Paper management requires a local authenticated Console")
    if studio_world is not None:
        from .studio_body import StudioWorld
        from .talk_studio import TalkStudioWorld
        if (type(studio_world) not in (StudioWorld, TalkStudioWorld) or type(auth) is not ConsoleLogin
                or not callable(studio_stop) or (lan is not None and not studio_phone)
                or studio_presentation is not None and type(studio_presentation) is not PresentationView):
            raise ValueError("Studio requires the exact private Body and authenticated Console")
        if (studio_presentation is not None and studio_presentation.renderer_origin is not None
                and (not local_http or not 1024 <= port <= 65535)):
            raise ValueError("separate localhost renderer requires authenticated 127.0.0.1 HTTP Studio on a high port")
    elif studio_stop is not None or studio_presentation is not None:
        raise ValueError("Studio presentation requires the exact private Body")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    names = ({str(lan.address.ip)} if lan is not None else
             {"127.0.0.1"} if local_http else {"127.0.0.1", "localhost"})
    hosts = {f"{name}:{port}" for name in names}
    if port == (443 if auth is not None and not local_http else 80):
        hosts |= names
    signed_home = (
        (ASSETS / "index.html")
        .read_text(encoding="utf-8")
        .replace('data-auth-required="false"', 'data-auth-required="true"', 1)
        if auth is not None
        else None
    )
    if local_http and paper_world is not None and paper_world.management_configured:
        signed_home = signed_home.replace(
            'data-paper-management="false"', 'data-paper-management="true"', 1,
        )
    if studio_world is not None and not studio_phone:
        signed_home = signed_home.replace(
            '<h1>Console</h1>', '<h1>Console</h1> · <a href="/studio">Studio</a>', 1,
        )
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
        if lan is not None and (request.client is None or not lan.permits(request.client.host)):
            return JSONResponse({"status": "REJECTED", "reason": "NETWORK"}, status_code=403)
        if local_http and (request.client is None or request.client.host != "127.0.0.1"):
            return JSONResponse({"status": "REJECTED", "reason": "NETWORK"}, status_code=403)
        if host not in hosts or request.headers.getlist("host") != [host]:
            return JSONResponse({"status": "REJECTED", "reason": "HOST"}, status_code=403)
        scheme = "https" if auth is not None and not local_http else "http"
        if auth is not None:
            if request.scope.get("scheme") != scheme:
                return JSONResponse({"status": "REJECTED", "reason": "HTTPS"}, status_code=403)
            # An independently mounted prefix must not bypass the auth route boundary.
            if request.scope.get("root_path"):
                return JSONResponse({"status": "REJECTED", "reason": "PATH"}, status_code=403)
        path = request.url.path
        if studio_phone:
            # Exact allowlist BEFORE any management handler or credentials.
            # The listener exposes only fixed typed audio routes, no renderer or arbitrary proxy.
            if not phone_route(request.method, path):
                return JSONResponse({}, status_code=404)
            if any(key in request.headers for key in (
                "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto",
                "x-forwarded-port", "x-real-ip",
            )):
                return JSONResponse({"status": "REJECTED"}, status_code=403)
        world_request = paper_world is not None and request.scope["path"].rstrip("/") in (
            WORLD_STATUS, WORLD_START, WORLD_STOP,
        )
        studio_request = studio_world is not None and request.scope["path"].rstrip("/") in STUDIO_ROUTES
        if studio_request or studio_phone:
            cookies = request.headers.getlist("cookie")
            if (path != request.scope["path"] or (path != "/" and path.endswith("/"))
                    or request.scope.get("raw_path") != path.encode()
                    or request.scope.get("query_string") or len(cookies) > 1
                    or (cookies and sum(
                        part.partition("=")[0].strip() == auth.cookie_name
                        for part in cookies[0].split(";")
                    ) > 1)):
                return JSONResponse({"status": "REJECTED"}, status_code=400)
            if request.headers.getlist("origin") not in ([], [f"{scheme}://{host}"]):
                return JSONResponse({"status": "REJECTED"}, status_code=403)
        if world_request:
            if (
                request.client is None or request.client.host != "127.0.0.1"
                or request.headers.getlist("origin") not in ([], [f"{scheme}://{host}"])
            ):
                return JSONResponse({"status": "REJECTED"}, status_code=403)
            cookies = request.headers.getlist("cookie")
            if (
                path != request.scope["path"] or path.endswith("/")
                or request.scope.get("raw_path") != path.encode()
                or request.scope.get("query_string") or len(cookies) > 1
                or (cookies and sum(
                    part.partition("=")[0].strip() == auth.cookie_name for part in cookies[0].split(";")
                ) > 1)
            ):
                return JSONResponse({"status": "REJECTED"}, status_code=400)
        action = None
        if auth is not None and path.startswith("/api/"):
            action = path if request.method == "POST" and path in (LOGIN, LOGOUT) else "verify"
        body = bytearray()
        world_read = world_request and request.method == "GET"
        studio_read = studio_request and path in STUDIO_READ_ROUTES and request.method == "GET"
        if request.method == "POST" or world_read or studio_read:
            if not world_read and not studio_read and (
                request.headers.getlist("origin") != [f"{scheme}://{host}"]
                or request.headers.getlist("x-relay-console") != ["manage"]
                or request.headers.getlist("content-type") != ["application/json"]
            ):
                return JSONResponse({"status": "REJECTED", "reason": "ORIGIN"}, status_code=403)
            login_request = action == LOGIN
            chat_request = path == "/api/paper/chat"
            body_limit = 2048 if login_request or chat_request else 32
            if studio_request:
                body_limit = 4096
            if world_read or studio_read:
                body_limit = 0
            elif world_request and path == WORLD_STOP:
                body_limit = 128
            try:
                async with asyncio.timeout(2):
                    async for chunk in request.stream():
                        if len(body) + len(chunk) > body_limit:
                            return JSONResponse({"status": "REJECTED"}, status_code=413)
                        body += chunk
            except TimeoutError:
                return JSONResponse({"status": "REJECTED"}, status_code=408)
            if studio_request and not studio_read:
                try:
                    request.state.studio_fields = decode_request(body + b"\n")
                except (ValueError, TypeError, RecursionError):
                    return JSONResponse({"status": "REJECTED"}, status_code=400)
            elif chat_request:
                try:
                    request.state.paper_line = OracleLine.parse(body)
                except (ValueError, TypeError, RecursionError):
                    return JSONResponse({"status": "REJECTED"}, status_code=400)
            elif world_request and path == WORLD_STOP and not world_read:
                try:
                    request.state.paper_stop = _shutdown_confirmation(body)
                except (ValueError, RecursionError):
                    return JSONResponse({"status": "REJECTED"}, status_code=400)
            elif not world_read and not studio_read and not login_request and body.strip() != b"{}":
                return JSONResponse({"status": "REJECTED"}, status_code=400)
        reply = None
        token = None
        if action is not None:
            token = request.cookies.get(auth.cookie_name)
            try:
                if action == LOGIN:
                    reply = await auth.login(body)
                elif action == LOGOUT:
                    reply = await auth.logout(token)
                elif await auth.verify(token) is not True:
                    reply = JSONResponse({"status": "LOGIN_REQUIRED"}, status_code=401)
                else:
                    request.state.console_authenticated = True
            except (OSError, SessionStateError):
                reply = JSONResponse({"status": "UNAVAILABLE"}, status_code=503)
        if reply is None:
            reply = await call_next(request)
            if action == "verify" and not getattr(request.state, "paper_auth_lost", False):
                auth.refresh_cookie(reply, token)
        reply.headers["Cache-Control"] = "no-store"
        reply.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
            + ("; img-src 'self' blob:" if studio_world is not None and path == STUDIO_STAGE else "")
            + (f"; frame-src {studio_presentation.renderer_origin}"
               if studio_world is not None and path == STUDIO_SPEAKER and studio_presentation is not None
               and studio_presentation.renderer_origin is not None else "")
        )
        reply.headers["X-Content-Type-Options"] = "nosniff"
        if studio_phone:
            reply.headers["Permissions-Policy"] = "microphone=(), camera=(), geolocation=()"
            reply.headers["Referrer-Policy"] = "no-referrer"
        return reply

    @app.get("/")
    async def home():
        if studio_phone:
            return FileResponse(ASSETS / "studio-phone.html")
        if signed_home is not None:
            return HTMLResponse(signed_home)
        return FileResponse(ASSETS / "index.html")

    @app.get("/assets/{name}")
    async def asset(name: str):
        if studio_phone:
            if name not in STUDIO_PHONE_ASSETS:
                return JSONResponse({}, status_code=404)
            return FileResponse(ASSETS / name)
        if name not in ("console.js", "console.css") and not (
            studio_world is not None and name in ("studio.js", "studio.css", "stage.js", "stage.css", "speech_feed.mjs",
                                                     "speaker.mjs", "renderer_port.mjs", "speaker.css")
        ):
            return JSONResponse({}, status_code=404)
        return FileResponse(ASSETS / name)

    async def paper_denial(token):
        try:
            return None if await auth.verify(token) is True else 401
        except (OSError, SessionStateError):
            return 503

    async def checked_paper(request, operation):
        result = await operation
        # No data or renewed Cookie after a lost grant, including mid-operation.
        denial = getattr(request.state, "paper_auth_lost", None)
        if denial is None:
            denial = await paper_denial(request.cookies.get(auth.cookie_name))
        if denial is None:
            return result
        request.state.paper_auth_lost = denial
        status = "LOGIN_REQUIRED" if denial == 401 else "UNAVAILABLE"
        return JSONResponse({"status": status}, status_code=denial)

    async def guarded(request, operation, *, atomic_issue=False, **values):
        # The controller rechecks after its probe. A deferred adapter must
        # recheck this same authority at its own final, fixed issue point.
        state, token = request.state, request.cookies.get(auth.cookie_name)

        async def authorize():
            if not token or getattr(state, "paper_auth_lost", None) is not None:
                return False
            denial = await paper_denial(token)
            if denial is not None:
                state.paper_auth_lost = denial
                return False
            return token is not None

        def issue_authorized(issue):
            if not token or getattr(state, "paper_auth_lost", None) is not None:
                raise _AuthorizationRequired
            started = False

            def enter():
                nonlocal started
                started = True
                return issue()

            try:
                allowed, result = auth.sessions.while_current(token, enter)
            except (OSError, SessionStateError):
                if started:
                    raise  # The bounded dispatch may already have written.
                state.paper_auth_lost = 503
                raise _AuthorizationRequired from None
            if not allowed:
                state.paper_auth_lost = 401
                raise _AuthorizationRequired
            return result

        try:
            if atomic_issue:
                values["issue_authorized"] = issue_authorized
            return await operation(**values, authorize=authorize)
        finally:
            token = None  # A retained deadline cannot keep this request alive.

    if paper_world is not None:
        @app.get(WORLD_STATUS)
        async def paper_status(request: Request):
            return await checked_paper(request, paper_world.snapshot(confirm_players=not local_http))

        @app.post(WORLD_START)
        async def paper_start(request: Request):
            return await checked_paper(
                request, guarded(request, paper_world.start, atomic_issue=True),
            )

        @app.post(WORLD_STOP)
        async def paper_stop(request: Request):
            return await checked_paper(
                request,
                guarded(request, paper_world.shutdown, atomic_issue=True,
                        confirm_players=not local_http, **request.state.paper_stop),
            )

    @app.get("/api/paper/chat")
    async def public_feed(request: Request):
        if not getattr(request.state, "console_authenticated", False):
            return await PaperChat().snapshot()
        query = request.query_params
        first = query.get("first")
        if query and (query.multi_items() != [("first", first)] or not FEED_KEY.fullmatch(first)):
            return JSONResponse({"status": "REJECTED"}, status_code=400)
        return await checked_paper(request, paper.snapshot(first))

    @app.post("/api/paper/chat")
    async def publish(request: Request):
        if request.query_params:
            return JSONResponse({"status": "REJECTED"}, status_code=400)
        if not getattr(request.state, "console_authenticated", False):
            return {"status": "UNAVAILABLE"}
        if paper.publish_owned is not None:
            return await checked_paper(
                request, guarded(request, paper.send, atomic_issue=True, line=request.state.paper_line)
            )
        return await checked_paper(request, paper.send(request.state.paper_line))

    @app.get("/api/self/status")
    async def self_status():
        return await status()

    @app.get("/api/self/inspect/{target}")
    async def inspection(target: str, request: Request):
        if target not in INSPECTIONS:
            return JSONResponse({}, status_code=404)
        try:
            params = inspection_options(target, request.query_params.multi_items(), query=True)
        except ValueError:
            return JSONResponse({"status": "REJECTED"}, status_code=400)
        if params.get("prompt") and (
            auth is not None or lan is not None
            or request.client is None or request.client.host != "127.0.0.1"
        ):
            # Another Console config may point at the same Runtime directory.
            return JSONResponse({"status": "REJECTED"}, status_code=403)
        data = await call("runtime.sock", "inspect", target=target, **params)
        return (
            data if data is not None else JSONResponse({"status": "UNAVAILABLE"}, status_code=503)
        )

    @app.post("/api/self/{operation}")
    async def manage(operation: str):
        if local_start_only and operation in ("start", "restart"):
            return dict(status="REJECTED", reason="LOCAL_DEV_START_REQUIRED")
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

    if studio_world is not None:
        install_studio(app, studio_world, studio_stop, auth, ASSETS,
                       studio_presentation or PresentationView(), phone=studio_phone,
                       phone_audio=studio_phone_audio)

    return app


def serve_console(
    root, config, port, *, lan=None, local_start_only=False,
    paper_chat=None, owned_paper: PaperWorld | None = None,
    local_http: bool = False,
):
    import uvicorn

    if type(local_http) is not bool or (local_http and lan is not None):
        raise ValueError("authenticated HTTP requires explicit loopback")
    if lan is not None:
        if type(lan) is not LanEndpoint:
            raise ValueError("invalid Console endpoint")
        require_home_bind(lan.address)
    if owned_paper is not None and (
        not local_http or type(owned_paper) is not PaperWorld
        or not owned_paper.management_configured
    ):
        raise ValueError("Paper lifecycle requires an authenticated local Console")
    if paper_chat is not None and (
        type(paper_chat) is not PaperChat or paper_chat.allow_public_send
    ):
        raise ValueError("Server-side Paper sends must come from the configured owner")
    if owned_paper is not None:
        # Chat and an explicitly granted lifecycle share the same controller.
        paper_chat = PaperChat(
            read=None if paper_chat is None else paper_chat.read, lan=False,
            publish_owned=owned_paper.publish_oracle, allow_public_send=True,
        )
    auth = (ConsoleLogin(session_store(root, config, local_http=local_http), secure_cookie=not local_http)
            if local_http or lan is not None else None)
    tls = lan.tls() if lan is not None else {}
    uvicorn.run(
        app_for(
            root, config, port, auth=auth, lan=lan,
            local_start_only=local_start_only, local_http=local_http,
            paper_chat=paper_chat, paper_world=owned_paper,
        ),
        host=str(lan.address.ip) if lan is not None else "127.0.0.1",
        port=port,
        access_log=False,
        proxy_headers=False,
        limit_concurrency=32,
        **tls,
    )
