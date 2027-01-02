"""Closed Studio LAN opt-in composition, entirely in-process CPU fixtures."""
import asyncio
import errno
import sys
from contextlib import asynccontextmanager
from ipaddress import IPv4Interface
from pathlib import Path
from uuid import uuid4

import pytest

from relay_v02 import cli, console, studio_runner
from relay_v02.console_login import COOKIE, HTTP_COOKIE, set_password
from relay_v02.console_settings import LanEndpoint, session_store
from relay_v02.storage import create, exclusive, restore
from relay_v02.studio_presentation import StudioPresentation
from relay_v02.studio_runner import StudioStartup, studio_session
from test_v02_e0_broadcast import SOUL
from test_v02_e2_studio_session import StudioProxy

LAN_TABLE = '''
[console]
access = "lan"
address = "192.168.8.23/24"
cert = "host.pem"
key = "host.key"
ca = "ca.pem"
'''


def write_config(path, *, lan=True):
    path.write_text(f'''
directory = "self"
world = "studio_private"
backend = "mock"
[studio_private]
world_id = "test"
self_id = "{uuid4()}"
soul_version = "{'0' * 64}"
[studio_private.presentation]
renderer_origin = "http://localhost:9000"
''' + (LAN_TABLE if lan else ""))


def test_normal_config_allows_only_explicit_valid_lan(tmp_path):
    path = tmp_path / "studio.toml"
    write_config(path)
    launch_options = {}
    data = cli.config(path, False, launch_options=launch_options)
    assert len(data) == 9 and type(data[4]) is StudioStartup
    lan = launch_options["lan"]
    assert type(lan) is LanEndpoint and lan.address == IPv4Interface("192.168.8.23/24")
    assert lan.cert == tmp_path / "host.pem"
    path.write_text(path.read_text().replace("192.168.8.23/24", "0.0.0.0/24"))
    with pytest.raises(ValueError, match="specific private IPv4"):
        cli.config(path, False)


@pytest.mark.parametrize("lan,port,flags,command,ok", [
    (True, 8766, ["--arm-private-aituber", "--local-console-http"], "studio", True),
    (False, None, ["--arm-private-aituber", "--local-console-http"], "studio", True),
    (True, None, ["--arm-private-aituber", "--local-console-http"], "studio", False),
    (False, 8766, ["--arm-private-aituber", "--local-console-http"], "studio", False),
    (True, 8766, ["--arm-private-aituber"], "studio", False),
    (True, 8766, ["--local-console-http"], "studio", False),
    (True, 8766, [], "studio", False),
    (True, 8765, ["--arm-private-aituber", "--local-console-http"], "studio", False),
    (True, 9000, ["--arm-private-aituber", "--local-console-http"], "studio", False),
    (True, 1023, ["--arm-private-aituber", "--local-console-http"], "studio", False),
    (True, 65536, ["--arm-private-aituber", "--local-console-http"], "studio", False),
    (True, 8766, [], "console", False),
    (True, 8766, [], "console-password", False),
])
def test_studio_launch_arms_lan_explicitly(tmp_path, monkeypatch, lan, port, flags, command, ok):
    path = tmp_path / "studio.toml"
    write_config(path, lan=lan)
    started = []

    async def session(*args, **kwargs):
        started.append((args, kwargs))

    monkeypatch.setattr(cli, "studio_session", session)
    argv = ["relay", command, "--config", str(path), *flags]
    if port is not None:
        argv += ["--studio-lan-port", str(port)]
    monkeypatch.setattr(sys, "argv", argv)
    assert cli.main() == (0 if ok else 1)
    assert len(started) == int(ok)
    if ok:
        kwargs = started[0][1]
        if lan:
            assert kwargs["lan_port"] == 8766 and isinstance(kwargs["lan"], LanEndpoint)
        else:
            assert "lan" not in kwargs and "lan_port" not in kwargs


@pytest.fixture
def no_control_socket(monkeypatch):
    @asynccontextmanager
    async def window(*args):
        yield
    monkeypatch.setattr(studio_runner, "endpoint", window)
    monkeypatch.setattr(studio_runner, "runtime_window", window)


def arrange(tmp_path, *, lan_password=True):
    root = tmp_path / "self"
    sid = create(root, SOUL, [])
    cfg = tmp_path / "studio.toml"
    cfg.write_text("test scope")
    set_password(session_store(root, cfg, local_http=True), "local-fixture-password")
    if lan_password:
        set_password(session_store(root, cfg, local_http=False), "lan-fixture-password")
    world = StudioStartup("test", sid, restore(root).soul.version,
                          presentation=StudioPresentation("fixture", renderer_origin="http://localhost:9000"))
    lan = LanEndpoint(IPv4Interface("192.168.8.23/24"), Path("cert"), Path("key"), Path("CA"))
    return root, cfg, world, lan


def tls_for(lan):
    return dict(ssl_certfile=str(lan.cert), ssl_keyfile=str(lan.key))


@pytest.mark.parametrize("mode", ["success", "lan-error", "local-return"])
def test_single_runtime_two_views_and_joint_shutdown(tmp_path, monkeypatch, no_control_socket, mode):
    async def scenario():
        root, cfg, world, lan = arrange(tmp_path)
        monkeypatch.setattr(LanEndpoint, "tls", tls_for)
        backend = StudioProxy()
        sessions, apps, retired = [], [], []
        both = asyncio.Event()

        def app_for(_root, _config, port, **kwargs):
            apps.append((port, kwargs))
            return kwargs

        monkeypatch.setattr(console, "app_for", app_for)

        async def serve_local(app, port, stop):
            assert port == 8765 and app["auth"].cookie_name == HTTP_COOKIE
            assert app["local_http"] is True and "studio_presentation" in app
            assert "studio_phone" not in app and "lan" not in app
            both.set()
            if mode == "local-return":
                return
            await stop.wait()
            retired.append("local")

        async def serve_phone(app, port, stop, endpoint, tls):
            assert port == 8766 and endpoint is lan and tls == tls_for(lan)
            assert app["studio_phone"] is True and app["auth"].cookie_name == COOKIE
            assert app["auth"].secure_cookie and "studio_presentation" not in app
            assert "local_http" not in app and app["lan"] is lan
            await both.wait()
            local = apps[0][1]
            assert local["studio_world"] is app["studio_world"]
            assert local["studio_stop"] is app["studio_stop"]
            assert local["auth"].sessions.directory != app["auth"].sessions.directory
            if mode == "lan-error":
                raise OSError(errno.EADDRINUSE, "inert LAN bind failure")
            if mode == "local-return":
                await stop.wait()
                retired.append("lan")
                return
            body = app["studio_world"]
            session = body.identity[1]
            assert session == sessions[0].session_id
            viewer = body.admit_viewer("phone fixture", session_id=session)
            body.submit_comment(viewer, "こんにちは？", session_id=session)
            async with asyncio.timeout(5):
                while len(local["studio_world"].sent) != 1:
                    await asyncio.sleep(.005)
            assert len(backend.replies) == 1
            app["studio_stop"]()
            assert stop.is_set()
            retired.append("lan")

        async def run():
            await studio_session(root, cfg, 8765, world, backend, lan=lan, lan_port=8766,
                                 serve=serve_local, serve_lan_listener=serve_phone,
                                 on_active=sessions.append, signals=False)

        if mode == "lan-error":
            with pytest.raises(OSError, match="inert LAN"):
                await run()
        else:
            await run()
        assert len(sessions) == 1 and len(apps) == 2 and not backend.connected
        assert not apps[0][1]["studio_world"].connected
        assert ("local" in retired or mode == "local-return")
        assert ("lan" in retired or mode == "lan-error")
        with exclusive(root):
            assert restore(root).self_id == world.self_id

    asyncio.run(scenario())


@pytest.mark.parametrize("fault", ["tls", "lan-password"])
def test_no_runtime_if_lan_admission_fails(tmp_path, monkeypatch, fault):
    async def scenario():
        root, cfg, world, lan = arrange(tmp_path, lan_password=fault != "lan-password")

        def tls(endpoint):
            if fault == "tls":
                raise ValueError("invalid synthetic TLS")
            return tls_for(endpoint)

        async def forbidden(*_args, **_kwargs):
            pytest.fail("invalid LAN admission started cognition or listener")

        monkeypatch.setattr(LanEndpoint, "tls", tls)
        monkeypatch.setattr(studio_runner, "start", forbidden)
        with pytest.raises(ValueError):
            await studio_session(root, cfg, 8765, world, StudioProxy(), lan=lan, lan_port=8766,
                                 serve=forbidden, serve_lan_listener=forbidden, signals=False)
        with exclusive(root):
            assert restore(root).self_id == world.self_id

    asyncio.run(scenario())


def test_lan_listener_binds_only_selected_private_interface_and_owns_socket(tmp_path, monkeypatch):
    from types import SimpleNamespace

    async def scenario():
        _, _, _, lan = arrange(tmp_path)
        stop = asyncio.Event()
        recorded = {}

        class Socket:
            def bind(self, address):
                recorded["bound"] = address
            def listen(self):
                recorded["listen"] = True
            def setblocking(self, value):
                recorded["blocking"] = value
            def close(self):
                recorded["closed"] = True

        class Config:
            def __init__(self, app, **kwargs):
                recorded["app"] = app
                recorded["config"] = kwargs

        class Server:
            started = False
            def __init__(self, config):
                pass
            async def serve(self, *, sockets):
                assert len(sockets) == 1 and isinstance(sockets[0], Socket)
                self.started = True

        app = object()
        # Replace only this module's socket namespace, never asyncio's sockets.
        monkeypatch.setattr(studio_runner, "socket", SimpleNamespace(
            AF_INET=2, SOCK_STREAM=1, socket=lambda family, kind: Socket()))
        monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(Config=Config, Server=Server))
        await studio_runner.serve_lan(app, 8766, stop, lan, tls_for(lan))
        assert recorded["bound"] == ("192.168.8.23", 8766)
        assert recorded["listen"] and not recorded["blocking"] and recorded["closed"]
        assert recorded["app"] is app
        assert recorded["config"]["proxy_headers"] is False
        assert recorded["config"]["ssl_keyfile"] == str(lan.key)
        assert recorded["config"]["ssl_certfile"] == str(lan.cert)
        assert recorded["config"]["host"] == "192.168.8.23"
        assert recorded["config"]["port"] == 8766

    asyncio.run(scenario())
