"""In-process HTTP against the real Console app; no listener or credentials."""

import asyncio
import json
from http.cookies import SimpleCookie

import pytest

from relay_v02.console import app_for
from relay_v02.console_auth import ConsoleSessions
from relay_v02.console_login import COOKIE, LOGIN, LOGOUT, ConsoleLogin, PasswordVerifier

HOST = "localhost:8765"
STATUS = "/api/self/status"


async def http(
    app,
    path,
    *,
    form=None,
    cookie=None,
    scheme="https",
    origin=True,
    raw=None,
    root_path="",
    capture=None,
    host=None,
):
    host = HOST if host is None else host
    method = "GET" if form is None and raw is None else "POST"
    headers = [(b"host", host.encode())]
    if method == "POST":
        headers += [(b"content-type", b"application/json"), (b"x-relay-console", b"manage")]
        if origin:
            headers.append((b"origin", f"{scheme}://{host}".encode()))
    if cookie:
        headers.append((b"cookie", cookie.encode()))
    body = raw if raw is not None else json.dumps(form).encode() if form is not None else b""
    seen = False
    complete = asyncio.Event()
    output = []

    async def receive():
        nonlocal seen
        if not seen:
            seen = True
            return {"type": "http.request", "body": body, "more_body": False}
        await complete.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        output.append(message)
        if message["type"] == "http.response.body" and not message.get("more_body"):
            complete.set()

    async with asyncio.timeout(3):
        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.4"},
                "method": method,
                "scheme": scheme,
                "http_version": "1.1",
                "root_path": root_path,
                "path": path,
                "raw_path": path.encode(),
                "headers": headers,
                "query_string": b"",
            },
            receive,
            send,
        )
    if capture is not None:
        capture.extend(
            msg.get("body", b"") for msg in output if msg["type"] == "http.response.body"
        )
    first = output[0]
    return first["status"], dict(first["headers"])


def token(headers):
    cookies = SimpleCookie()
    cookies.load(headers[b"set-cookie"].decode())
    value = cookies[COOKIE]
    assert value["secure"] and value["httponly"] and value["samesite"] == "strict"
    assert value["path"] == "/" and not value["domain"]
    return f"{COOKIE}={value.value}"


def test_explicit_https_console_login_persistence_and_device_logout(tmp_path):
    async def case():
        salt = b"T" * 32  # test-only credential
        verifier = PasswordVerifier(salt, PasswordVerifier.hash_password(b"fixture", salt))
        store = ConsoleSessions(tmp_path / "auth")
        auth = ConsoleLogin(store, verifier)
        app = app_for(tmp_path / "self", tmp_path / "relay.toml", 8765, auth=auth)
        assert (await http(app, STATUS, scheme="http"))[0] == 403
        assert (await http(app, STATUS))[0] == 401
        assert (await http(app, "/prefix" + STATUS, root_path="/prefix"))[0] == 403
        assert (await http(app, LOGIN, form={"password": "fixture"}, origin=False))[0] == 403
        assert (await http(app, LOGIN, raw=b'{"password":"a","password":"fixture"}'))[0] == 400
        assert (await http(app, LOGIN, raw=b"x" * 2049))[0] == 413
        a = token((await http(app, LOGIN, form={"password": "fixture"}))[1])
        b = token((await http(app, LOGIN, form={"password": "fixture"}))[1])
        assert (await http(app, STATUS, cookie=a))[0] == 200
        app = app_for(
            tmp_path / "self",
            tmp_path / "relay.toml",
            8765,
            auth=ConsoleLogin(ConsoleSessions(store.directory), verifier),
        )
        assert (await http(app, STATUS, cookie=a))[0] == 200
        logged_out, headers = await http(app, LOGOUT, form={}, cookie=a)
        assert logged_out == 200 and b"Max-Age=0" in headers[b"set-cookie"]
        assert (await http(app, STATUS, cookie=a))[0] == 401
        assert (await http(app, STATUS, cookie=b))[0] == 200
        store.path.write_text("corrupt")
        assert (await http(app, STATUS, cookie=b))[0] == 503

    asyncio.run(case())


def test_rate_limit_and_existing_local_default(tmp_path):
    async def case():
        salt = b"V" * 32
        verifier = PasswordVerifier(salt, PasswordVerifier.hash_password(b"fixture", salt))
        now = 100
        auth = ConsoleLogin(ConsoleSessions(tmp_path / "auth"), verifier, clock=lambda: now)
        app = app_for(tmp_path / "self", tmp_path / "relay.toml", 8765, auth=auth)
        for _ in range(3):
            assert (await http(app, LOGIN, form={"password": "wrong"}))[0] == 401
        assert (await http(app, LOGIN, form={"password": "fixture"}))[0] == 429
        now += 10
        assert (await http(app, LOGIN, form={"password": "fixture"}))[0] == 200
        default = app_for(tmp_path / "self", tmp_path / "relay.toml", 8765)
        assert (await http(default, STATUS, scheme="http"))[0] == 200

    asyncio.run(case())


def test_verified_api_errors_are_not_reclassified_as_auth_errors(tmp_path):
    async def case():
        salt = b"V" * 32
        verifier = PasswordVerifier(salt, PasswordVerifier.hash_password(b"fixture", salt))
        store = ConsoleSessions(tmp_path / "auth")
        app = app_for(
            tmp_path / "self", tmp_path / "relay.toml", 8765, auth=ConsoleLogin(store, verifier)
        )

        @app.get("/api/test-io-error")
        async def fail():
            raise OSError("ordinary handler failure")

        cookie = token((await http(app, LOGIN, form={"password": "fixture"}))[1])
        status, headers = await http(app, "/api/no-such-endpoint", cookie=cookie)
        assert status == 404 and token(headers) == cookie
        with pytest.raises(OSError, match="ordinary handler failure"):
            await http(app, "/api/test-io-error", cookie=cookie)
        store.path.write_text("corrupt")
        assert (await http(app, "/api/test-io-error", cookie=cookie))[0] == 503

    asyncio.run(case())


def test_served_home_selects_auth_ui_only_for_opt_in(tmp_path):
    async def case():
        salt = b"W" * 32
        auth = ConsoleLogin(
            ConsoleSessions(tmp_path / "auth"),
            PasswordVerifier(salt, PasswordVerifier.hash_password(b"fixture", salt)),
        )
        for option, scheme, expected in ((auth, "https", b"true"), (None, "http", b"false")):
            app = app_for(tmp_path / "self", tmp_path / "config", 8765, auth=option)
            capture = []
            status, headers = await http(app, "/", scheme=scheme, capture=capture)
            assert status == 200 and headers[b"cache-control"] == b"no-store"
            assert b'data-auth-required="' + expected + b'"' in b"".join(capture)

    asyncio.run(case())
