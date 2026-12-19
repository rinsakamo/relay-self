import asyncio
import json
import os
import signal
import socket
import sys
from contextlib import contextmanager
from http.cookies import SimpleCookie

import pytest

from relay_v02 import cli, paper_local
from relay_v02.console import serve_console
from relay_v02.console_login import HTTP_COOKIE, set_password
from relay_v02.console_settings import session_store
from relay_v02.minecraft_dev import ObservationStartup
from test_v02_b4_console_world import call

_PASSWORD = "isolated test password"
_STATUS = "/api/paper/status"

_STAND_IN = """
import socket
from pathlib import Path
import sys

with socket.socket() as listener:
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])))
    listener.listen()
    for line in sys.stdin:
        with open("trace", "a", encoding="utf-8") as trace:
            trace.write(line)
        if line == "stop\\n":
            Path("saved").write_text("fixture stopped normally")
            break
"""


@contextmanager
def _socket():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        yield listener


async def _request(app, path=_STATUS, *, cookie=None, form=None, peer="127.0.0.1"):
    return await call(
        app, cookie, path, form=form, peer=peer, scheme="http", host="127.0.0.1:8765"
    )


async def _wait(app, cookie, state):
    for _ in range(100):
        code, _, data = await _request(app, cookie=cookie)
        assert code == 200
        if data.get("status") == state:
            return data
        await asyncio.sleep(0.04)
    raise AssertionError(f"Paper did not reach {state}: {data}")


@pytest.fixture
def scene(tmp_path, monkeypatch):
    try:
        with _socket() as s:
            port = s.getsockname()[1]
    except PermissionError:
        pytest.skip("loopback listeners unavailable")
    target = ObservationStartup(port, "TestRelay")
    world = tmp_path / "paper"
    world.mkdir(mode=0o700)
    stub = tmp_path / "java-fixture"
    stub.write_text("#!" + sys.executable + "\n" + _STAND_IN, encoding="utf-8")
    stub.chmod(0o700)
    (world / "paper.jar").write_text("no Java is used")
    (world / "eula.txt").write_text("eula=true\n")
    (world / "server.properties").write_text(
        "enable-rcon=false\nenable-query=false\nlevel-type=minecraft\\:normal\n"
    )
    monkeypatch.setattr(paper_local, "_JAVA", stub)
    config_file = tmp_path / "relay.toml"
    me = tmp_path / "self"
    me.mkdir()
    cfg = f"""directory = "self"
world = "minecraft_observe"
[minecraft_observe]
isolated_dev = true
port = {port}
username = "TestRelay"
"""
    config_file.write_text(cfg, encoding="utf-8")
    set_password(session_store(me, config_file, local_http=True), _PASSWORD)
    yield world, target, me, config_file
    # Failure cleanup is only for the exact synthetic child minted by this test.
    saved_owner = world / ".relay-paper/owner.json"
    if saved_owner.exists():
        spec = json.loads(saved_owner.read_text())
        local = paper_local.LocalPaper(world, target)
        if local._identity(paper_local._Child.from_document(spec)):
            os.kill(spec["pid"], signal.SIGTERM)


def _client(me, config_file, world):
    captured = {}
    import uvicorn

    def no_server(app, **options):
        captured.update(app=app, options=options)

    pytest_mock = pytest.MonkeyPatch()
    try:
        pytest_mock.setattr(uvicorn, "run", no_server)
        pytest_mock.setattr(sys, "argv", [
            "relay", "console", "--config", str(config_file), "--local-console-http",
            "--paper-directory", str(world), "--port", "8765",
        ])
        assert cli.main() == 0
    finally:
        pytest_mock.undo()
    assert captured["options"]["host"] == "127.0.0.1"
    assert captured["options"]["proxy_headers"] is False
    return captured["app"]


def test_product_local_console_starts_sends_reconnects_and_normally_stops(scene):
    world, _, me, cfg = scene

    async def run():
        app = _client(me, cfg, world)
        assert (await _request(app))[0] == 401
        assert (await _request(app, "/api/paper/start", form={}))[0] == 401
        code, headers, _ = await _request(app, "/api/auth/login", form={"password": _PASSWORD})
        assert code == 200
        cookies = SimpleCookie()
        cookies.load(headers[b"set-cookie"].decode())
        token = cookies[HTTP_COOKIE]
        assert token.value and token["httponly"] and not token["secure"]
        cookie = f"{HTTP_COOKIE}={token.value}"

        assert (await _request(app, cookie=cookie))[2]["status"] == "STOPPED"
        assert (await _request(app, "/api/paper/start", cookie=cookie, form={}))[2]["status"] == (
            "ACCEPTED"
        )
        await _wait(app, cookie, "RUNNING")
        assert (await _request(app, "/api/paper/start", cookie=cookie, form={}))[2]["status"] == (
            "REJECTED"
        )
        assert (await _request(app, "/api/self/shutdown", cookie=cookie, form={}))[2]["status"] == (
            "UNKNOWN"
        )
        assert (await _request(app, cookie=cookie))[2]["status"] == "RUNNING"

        # A new app retains no process object or stop token from the old app.
        app = _client(me, cfg, world)
        assert (await _request(app, cookie=cookie, peer="192.168.1.5"))[0] == 403
        view = await _wait(app, cookie, "RUNNING")
        assert view["can_shutdown"] and view["extra_confirmation"] is False
        assert (await _request(
            app, "/api/paper/chat", cookie=cookie, form={"text": "sent once 日本語"}
        ))[2] == {"status": "UNKNOWN"}
        payload = dict(confirmation=view["confirmation"], confirmed=True, players_confirmed=False)
        stopped = (await _request(app, "/api/paper/shutdown", cookie=cookie, form=payload))[2]
        assert stopped == {"status": "ACCEPTED"}
        assert (await _request(
            app, "/api/paper/shutdown", cookie=cookie, form=payload,
        ))[2]["status"] != "ACCEPTED"
        await _wait(app, cookie, "STOPPED")
        assert (world / "saved").is_file()
        wire = (world / "trace").read_text().splitlines()
        assert len(wire) == 2 and wire[1] == "stop"
        assert json.loads(wire[0].removeprefix("minecraft:tellraw @a "))["extra"] == [
            {"text": "sent once 日本語"}
        ]

    asyncio.run(run())


def test_foreign_listener_does_not_grant_start_stop_or_send(tmp_path):
    with _socket() as s:
        s.listen()
        world = tmp_path / "paper"
        world.mkdir()
        target = ObservationStartup(s.getsockname()[1], "TestRelay")
        controller = paper_local.LocalPaper(world, target).controller()

        async def run():
            view = await controller.snapshot()
            assert view["status"] == "UNKNOWN" and not view["can_start"] and not view["can_shutdown"]
            assert (await controller.start())["status"] == "REJECTED"

        asyncio.run(run())


def test_read_only_local_and_lan_cannot_enable_managed_paper(scene):
    world, target, me, cfg = scene
    owner = paper_local.LocalPaper(world, target).controller()
    with pytest.raises(ValueError, match="authenticated local Console"):
        serve_console(me, cfg, 8765, owned_paper=owner)
    with pytest.raises(ValueError, match="explicit loopback"):
        serve_console(me, cfg, 8765, owned_paper=owner, lan=object(), local_http=True)
    assert not (world / ".relay-paper").exists()
