"""Real ASGI and Studio Body, no live listener, browser, TLS file or LLM."""

import asyncio
import json
from http.cookies import SimpleCookie
from ipaddress import IPv4Interface
from uuid import uuid4

import pytest

from relay_v02.chat import SpeechBinding
from relay_v02.console import app_for
from relay_v02.console_auth import ConsoleSessions
from relay_v02.console_login import (
    COOKIE,
    HTTP_COOKIE,
    ConsoleLogin,
    PasswordVerifier,
    set_password,
)
from relay_v02.console_settings import LanEndpoint, session_store
from relay_v02.disclosure import SharedContext
from relay_v02.plugins import Ref
from relay_v02.storage import create, restore
from relay_v02.studio_body import StudioWorld
from relay_v02.studio_presentation import PresentationView
from relay_v02.studio_runner import StudioStartup, studio_session
from test_v02_console_login import http, token
from test_v02_e0_broadcast import PRIVATE, SOUL
from test_v02_e2_studio_session import StudioProxy, inprocess_control  # noqa: F401

LAN_HOST = "192.168.50.10:8876"
LOCAL_HOST = "127.0.0.1:8765"
PHONE_IP = "192.168.50.23"
PASSWORD = "test-only-owner-password"
STATUS = "/api/studio/status"
ADMIT = "/api/studio/viewer/admit"
COMMENT = "/api/studio/comment"
SPEECH = "/api/studio/speech-events"


def uid():
    return str(uuid4())


async def call(
    app,
    path,
    *,
    host=LAN_HOST,
    scheme="https",
    client=PHONE_IP,
    extra_headers=(),
    modify=None,
    **kwargs,
):
    capture = []

    async def requested(scope, receive, send):
        scope = {**scope, "client": (client, 41234)}
        scope["headers"] += list(extra_headers)
        if modify:
            scope = modify(scope)
        await app(scope, receive, send)

    code, headers = await http(requested, path, host=host, scheme=scheme, capture=capture, **kwargs)
    raw = b"".join(capture)
    if headers.get(b"content-type", b"").startswith(b"application/json"):
        return code, headers, json.loads(raw)
    return code, headers, raw


def pair(tmp_path, body):
    lan = LanEndpoint(
        IPv4Interface("192.168.50.10/24"), *(tmp_path / n for n in ("cert", "key", "ca"))
    )
    salt = b"L" * 32
    verifier = PasswordVerifier(salt, PasswordVerifier.hash_password(PASSWORD.encode(), salt))
    mobile_store = ConsoleSessions(tmp_path / "phone-sessions")
    local_store = ConsoleSessions(tmp_path / "pc-sessions")
    mobile_auth = ConsoleLogin(mobile_store, verifier)
    local_auth = ConsoleLogin(local_store, verifier, secure_cookie=False)
    stop = asyncio.Event()
    phone = app_for(
        tmp_path / "self",
        tmp_path / "studio.toml",
        8876,
        auth=mobile_auth,
        lan=lan,
        studio_phone=True,
        local_start_only=True,
        studio_world=body,
        studio_stop=stop.set,
    )
    local = app_for(
        tmp_path / "self",
        tmp_path / "studio.toml",
        8765,
        auth=local_auth,
        local_http=True,
        local_start_only=True,
        studio_world=body,
        studio_stop=stop.set,
        studio_presentation=PresentationView(renderer_origin="http://localhost:18781"),
    )
    return phone, local, mobile_store, local_store, stop


def test_phone_and_pc_are_one_studio_and_one_speech_authority(tmp_path):
    async def scenario():
        sid, session = uid(), uid()
        body = StudioWorld("studio", SharedContext(sid, "0" * 64))
        await body.connect(sid, session)
        await body.observe()
        phone, local, mobile, pc, stop = pair(tmp_path, body)
        try:
            assert (await call(phone, STATUS))[0] == 401
            assert (await call(phone, ADMIT, form={"session_id": session, "display_name": "Rin"}))[
                0
            ] == 401
            status, headers, _ = await call(phone, "/api/auth/login", form={"password": PASSWORD})
            assert status == 200
            c_phone = token(headers)
            c_pc = f"{HTTP_COOKIE}={pc.issue()}"
            # Secure-cookie session is not usable from PC HTTP, nor vice versa.
            assert (
                await call(
                    local,
                    STATUS,
                    host=LOCAL_HOST,
                    scheme="http",
                    client="127.0.0.1",
                    cookie=c_phone,
                )
            )[0] == 401
            assert (await call(phone, STATUS, cookie=c_pc))[0] == 401
            assert (await call(phone, STATUS, cookie=f"{COOKIE}={c_pc.split('=')[1]}"))[0] == 401
            # Trusted owner can choose previously registered handles, but name
            # matches are never treated as proof of a previously known viewer.
            common = {"session_id": session, "display_name": "<same>"}
            a = (
                await call(
                    local,
                    ADMIT,
                    host=LOCAL_HOST,
                    scheme="http",
                    client="127.0.0.1",
                    cookie=c_pc,
                    form=common,
                )
            )[2]["handle"]
            b = (await call(phone, ADMIT, cookie=c_phone, form=common))[2]["handle"]
            assert a != b
            status, headers, projected = await call(phone, STATUS, cookie=c_phone)
            assert status == 200 and len(projected["viewers"]) == 2
            assert {v["handle"] for v in projected["viewers"]} == {a, b}
            assert "floor_open" not in projected
            assert headers[b"cache-control"] == b"no-store"
            assert b"microphone=()" in headers[b"permissions-policy"]
            assert b"frame-src" not in headers[b"content-security-policy"]
            query = {"session_id": session, "handle": a, "text": "こんにちは <script>"}
            assert (
                await call(phone, COMMENT, cookie=c_phone, form={**query, "session_id": uid()})
            )[0] == 409
            assert (
                await call(phone, COMMENT, cookie=c_phone, form={**query, "reaction": "POSITIVE"})
            )[0] == 400
            assert (await call(phone, COMMENT, cookie=c_phone, form=query))[2][
                "status"
            ] == "ACCEPTED"
            binding = SpeechBinding(session, (await body.observe()).speech[0])
            ref = Ref(sid, session, uid(), uid())
            assert (
                await body.send_chat(binding, "こんにちは！ リルムだよ。", ref, expression="happy")
            ).status == "SENT"
            _, _, projection = await call(phone, STATUS, cookie=c_phone)
            assert projection["comments"][0]["status"] == "SENT"
            assert projection["outputs"] == [
                {
                    "response_to": projection["comments"][0]["speech_sequence"],
                    "text": "こんにちは！ リルムだよ。",
                    "expression": "happy",
                }
            ]
            assert ref.request_id not in json.dumps(
                projection
            ) and binding.speech.speaker not in json.dumps(projection)
            assert (await call(phone, SPEECH, cookie=c_phone))[0] == 404
            _, _, events = await call(
                local, SPEECH, host=LOCAL_HOST, scheme="http", client="127.0.0.1", cookie=c_pc
            )
            assert events["head"] == 1 and len(events["events"]) == 1
            assert (await call(phone, "/studio/speaker", cookie=c_phone))[0] == 404
            assert (
                await call(
                    local,
                    "/studio/speaker",
                    host=LOCAL_HOST,
                    scheme="http",
                    client="127.0.0.1",
                    cookie=c_pc,
                )
            )[0] == 200
            assert (
                await call(phone, "/api/studio/stop", cookie=c_phone, form={"session_id": session})
            )[0] == 404
            assert not stop.is_set() and body.accepting
            assert (
                await call(
                    local,
                    "/api/studio/stop",
                    host=LOCAL_HOST,
                    scheme="http",
                    client="127.0.0.1",
                    cookie=c_pc,
                    form={"session_id": session},
                )
            )[2]["status"] == "STOPPING"
            assert stop.is_set()
            _, _, closed = await call(phone, STATUS, cookie=c_phone)
            assert closed == dict(
                connected=True,
                session_id=None,
                accepting=False,
                viewers=[],
                comments=[],
                outputs=[],
            )
            assert (await call(phone, COMMENT, cookie=c_phone, form=query))[0] == 409
            mobile.revoke(c_phone.split("=", 1)[1])
            assert (await call(phone, STATUS, cookie=c_phone))[0] == 401
        finally:
            await body.close()

    asyncio.run(scenario())


def test_phone_lan_host_tls_origin_path_and_exact_capability_surface(tmp_path):
    async def scenario():
        sid, session = uid(), uid()
        body = StudioWorld("studio", SharedContext(sid, "0" * 64))
        await body.connect(sid, session)
        phone, _, store, _, _ = pair(tmp_path, body)
        c = f"{COOKIE}={store.issue()}"
        f = {"session_id": session, "display_name": "viewer"}
        try:
            for opts in (
                {"host": "localhost:8876"},
                {"host": "evil.local:8876"},
                {"scheme": "http"},
                {"client": "192.168.51.23"},
                {"client": "::ffff:192.168.50.23"},
                {"client": "192.168.50.255"},
                {"extra_headers": [(b"host", LAN_HOST.encode())]},
                {"extra_headers": [(b"x-forwarded-for", b"192.168.50.23")]},
                {"extra_headers": [(b"origin", b"https://evil.invalid")]},
            ):
                assert (await call(phone, STATUS, cookie=c, **opts))[0] == 403
            for modify in (
                lambda s: {**s, "raw_path": b"/api/studio/%73tatus"},
                lambda s: {**s, "query_string": b"x=1"},
            ):
                assert (await call(phone, STATUS, cookie=c, modify=modify))[0] == 400
            assert (await call(phone, STATUS, cookie=c, root_path="/prefix"))[0] == 403
            assert (await call(phone, STATUS, cookie=c, extra_headers=[(b"cookie", c.encode())]))[
                0
            ] == 400
            assert (await call(phone, STATUS, cookie=c + "; " + c))[0] == 400
            assert (await call(phone, ADMIT, form=f, cookie=c, origin=False))[0] == 403
            assert (
                await call(
                    phone, ADMIT, form=f, cookie=c, extra_headers=[(b"x-relay-console", b"manage")]
                )
            )[0] == 403
            assert (await call(phone, ADMIT, raw=b'{"x":1,"x":2}', cookie=c))[0] == 400
            assert (await call(phone, COMMENT, raw=b"x" * 4097, cookie=c))[0] == 413
            for path in (
                "/api/self/status",
                "/api/self/start",
                "/api/self/stop",
                "/api/paper/status",
                "/api/studio/floor/open",
                "/api/studio/viewer/revoke",
                "/api/studio/stop",
                "/api/studio/presentation",
                "/api/studio/portrait",
                SPEECH,
                "/studio/speaker",
                "/studio/stage",
                "/assets/console.js",
                "/assets/speech_feed.mjs",
                "/assets/renderer_port.mjs",
                "/assets/speaker.css",
                "/docs",
                "/openapi.json",
                "/studio/",
                "/api/auth/login/",
            ):
                for opts in ({}, {"form": {}}):
                    code, head, _ = await call(phone, path, cookie=c, **opts)
                    assert code == 404, (path, opts, code)
                    assert b"access-control-allow-origin" not in head
            code, h, _ = await call(
                phone,
                COMMENT,
                modify=lambda s: {**s, "method": "OPTIONS"},
                extra_headers=[(b"origin", b"https://evil.invalid")],
            )
            assert code == 404 and b"access-control-allow-origin" not in h
            assert not body.registry._viewers and not body.sent
        finally:
            await body.close()

    asyncio.run(scenario())


def test_phone_requires_explicit_lan_incomplete_mount_rejected(tmp_path):
    sid = uid()
    body = StudioWorld("studio", SharedContext(sid, "0" * 64))
    secure = ConsoleLogin(
        ConsoleSessions(tmp_path / "auth"), PasswordVerifier(b"T" * 32, b"D" * 32)
    )
    lan = LanEndpoint(
        IPv4Interface("192.168.50.10/24"), *(tmp_path / n for n in ("cert", "key", "ca"))
    )
    common = dict(studio_world=body, studio_stop=lambda: None, auth=secure, local_start_only=True)
    for opts in (
        {"lan": lan},
        {"studio_phone": True},
        {
            "studio_phone": True,
            "lan": lan,
            "studio_presentation": PresentationView(renderer_origin="http://localhost:18781"),
        },
        {"studio_phone": True, "lan": lan, "local_start_only": False},
        {
            "studio_phone": True,
            "lan": LanEndpoint(IPv4Interface("8.8.8.8/24"), lan.cert, lan.key, lan.ca),
        },
    ):
        with pytest.raises(ValueError):
            app_for(tmp_path, tmp_path / "cfg", 8876, **(common | opts))
    with pytest.raises(ValueError):
        app_for(
            tmp_path,
            tmp_path / "cfg",
            8876,
            auth=secure,
            lan=lan,
            studio_phone=True,
            local_start_only=True,
        )


def test_phone_revocation_at_final_issue_boundary(tmp_path, monkeypatch):
    async def scenario():
        sid, session = uid(), uid()
        body = StudioWorld("studio", SharedContext(sid, "0" * 64))
        await body.connect(sid, session)
        phone, _, store, _, _ = pair(tmp_path, body)
        ident = store.issue()
        original = store.while_current

        def revoked(value, issue):
            store.revoke(value)
            return original(value, issue)

        monkeypatch.setattr(store, "while_current", revoked)
        try:
            status, headers, _ = await call(
                phone,
                ADMIT,
                cookie=f"{COOKIE}={ident}",
                form={"session_id": session, "display_name": "viewer"},
            )
            assert status == 401 and b"set-cookie" not in headers and not body.registry._viewers
        finally:
            await body.close()

    asyncio.run(scenario())


@pytest.mark.usefixtures("inprocess_control")
def test_actual_single_runtime_two_apps_and_phone_static_and_logout(tmp_path, monkeypatch):
    async def scenario():
        root = tmp_path / "self"
        sid = create(root, SOUL, [PRIVATE])
        cfg = tmp_path / "studio.toml"
        cfg.write_text("disposable Studio fixture")
        lan = LanEndpoint(
            IPv4Interface("192.168.50.10/24"), *(tmp_path / n for n in ("cert", "key", "ca"))
        )
        tls = {"ssl_certfile": str(lan.cert), "ssl_keyfile": str(lan.key)}
        monkeypatch.setattr(LanEndpoint, "tls", lambda _self: tls)
        set_password(session_store(root, cfg, local_http=True), PASSWORD)
        set_password(session_store(root, cfg), PASSWORD)
        backend = StudioProxy()
        startup = StudioStartup("test", sid, restore(root).soul.version)
        sessions, local, finished = [], [], []
        local_ready = asyncio.Event()
        pc = dict(host=LOCAL_HOST, scheme="http", client="127.0.0.1")

        async def served(app, port, stop):
            assert port == 8765
            local.append(app)
            local_ready.set()
            await stop.wait()
            finished.append("pc")

        async def served_lan(phone, port, stop, endpoint, tls_settings):
            assert port == 8876 and endpoint == lan and tls_settings == tls
            await local_ready.wait()
            for page in ("/", "/studio"):
                code, _, data = await call(phone, page)
                assert code == 200 and b"studio-phone.js" in data
                assert b"studio/speaker" not in data
            for suffix in ("js", "css"):
                assert (await call(phone, f"/assets/studio-phone.{suffix}"))[0] == 200
            assert (await call(local[0], "/assets/studio-phone.js", **pc))[0] != 200
            code, headers, _ = await call(phone, "/api/auth/login", form={"password": PASSWORD})
            assert code == 200
            c_phone = token(headers)
            code, headers, _ = await call(local[0], "/api/auth/login", form={"password": PASSWORD}, **pc)
            assert code == 200
            cookies = SimpleCookie()
            cookies.load(headers[b"set-cookie"].decode())
            c_pc = f"{HTTP_COOKIE}={cookies[HTTP_COOKIE].value}"

            async def current():
                code, _, data = await call(phone, STATUS, cookie=c_phone)
                assert code == 200 and PRIVATE not in json.dumps(data)
                return data

            state = await current()
            session = state["session_id"]
            assert session == sessions[0].session_id
            code, _, admitted = await call(
                phone, ADMIT, cookie=c_phone, form={"session_id": session, "display_name": "Rin"}
            )
            assert code == 200
            code, _, submitted = await call(phone, COMMENT, cookie=c_phone, form={
                "session_id": session, "handle": admitted["handle"], "text": "こんにちは？",
            })
            assert code == 200 and submitted["status"] == "ACCEPTED"
            async with asyncio.timeout(5):
                while True:
                    state = await current()
                    if state["outputs"]:
                        break
                    await asyncio.sleep(.005)
            assert len(state["outputs"]) == 1 and state["comments"][0]["status"] == "SENT"
            assert state["outputs"][0]["response_to"] == state["comments"][0]["speech_sequence"]
            assert (await call(phone, SPEECH, cookie=c_phone))[0] == 404
            _, _, events = await call(local[0], SPEECH, cookie=c_pc, **pc)
            assert events["head"] == 1 and len(events["events"]) == 1
            assert (await call(phone, "/api/auth/logout", cookie=c_phone, form={}))[0] == 200
            assert (await call(phone, STATUS, cookie=c_phone))[0] == 401
            assert (await call(local[0], STATUS, cookie=c_pc, **pc))[0] == 200
            code, _, stopped = await call(local[0], "/api/studio/stop", cookie=c_pc, **pc, form={
                "session_id": session,
            })
            assert code == 200 and stopped["status"] == "STOPPING"
            assert stop.is_set()
            finished.append("phone")

        await studio_session(root, cfg, 8765, startup, backend,
                             serve=served, on_active=sessions.append, signals=False,
                             lan=lan, lan_port=8876, serve_lan_listener=served_lan)
        assert len(sessions) == len(backend.replies) == 1
        assert not backend.connected and set(finished) == {"pc", "phone"}
        assert restore(root).soul.version == startup.soul_version

    asyncio.run(scenario())
