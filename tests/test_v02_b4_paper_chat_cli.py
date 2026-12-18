"""Exercise the normal Console command without opening a listener."""

import asyncio
import json
import sys

import pytest
import uvicorn

import test_v02_console_login as wire
from relay_v02 import cli
from relay_v02.console_login import LOGIN, set_password
from relay_v02.console_settings import LanEndpoint, session_store

CHAT = "/api/paper/chat"
PASSWORD = "fixture-only-paper-read"
LAN = """
[console]
access = "lan"
address = "192.168.1.8/24"
cert = "host.pem"
key = "host.key"
ca = "ca.pem"
"""


@pytest.mark.parametrize("command", ["start", "console", "console-password"])
def test_chat_log_requires_console_on_authenticated_endpoint(tmp_path, monkeypatch, command):
    config = tmp_path / "relay.toml"
    config.write_text('directory="individual"\n')
    monkeypatch.setattr(
        sys, "argv",
        ["relay", command, "--config", str(config), "--paper-chat-log", "world/logs/latest.log"],
    )

    def no_listener(*args, **kwargs):
        pytest.fail("invalid invocation reached the listener")

    monkeypatch.setattr(uvicorn, "run", no_listener)
    assert cli.main() == 1


def test_cli_reads_only_requested_paper_feed_after_authorization(tmp_path, monkeypatch):
    cfg = tmp_path / "relay.toml"
    cfg.write_text('directory="individual"\n' + LAN)
    set_password(session_store(tmp_path / "individual", cfg), PASSWORD)
    log = tmp_path / "world" / "logs" / "latest.log"
    log.parent.mkdir(parents=True)
    apps = []
    monkeypatch.setattr(LanEndpoint, "tls", lambda _: {"ssl_certfile": "fixture-only"})
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: apps.append((app, kwargs)))
    monkeypatch.setattr(wire, "HOST", "192.168.1.8:8765")
    base = ["relay", "console", "--config", str(cfg)]
    for extra in ([], ["--paper-chat-log", "world/logs/latest.log"]):
        monkeypatch.setattr(sys, "argv", base + extra)
        assert cli.main() == 0

    async def check(app, address, *, expect_feed):
        async def peer(scope, receive, send):
            scope["client"] = (address, 1234)
            await app(scope, receive, send)

        assert (await wire.http(peer, CHAT, scheme="http"))[0] == 403
        assert (await wire.http(peer, CHAT))[0] == 401
        cookie = wire.token((await wire.http(peer, LOGIN, form={"password": PASSWORD}))[1])
        body = []
        assert (await wire.http(peer, CHAT, cookie=cookie, capture=body))[0] == 200
        result = json.loads(b"".join(body))
        assert result["read"] == ("OK" if expect_feed else "UNAVAILABLE")
        assert result["can_send"] is False
        assert result["management"] == "UNAVAILABLE"
        assert result["messages"] == (
            [{"speaker": "<Alex>", "text": "hello from Paper"}] if expect_feed else []
        )
        body = []
        assert (await wire.http(
            peer, CHAT, cookie=cookie, form={"text": "no publisher"}, capture=body,
        ))[0] == 200
        assert json.loads(b"".join(body)) == {"status": "UNAVAILABLE"}

    log.write_text(
        "[12:34:55] [Server thread/INFO]: Alex joined the game\n"
        "[12:34:56] [Async Chat Thread - #0/INFO]: <Alex> hello from Paper\n"
    )
    for (app, kwargs), enabled in zip(apps, (False, True), strict=True):
        assert kwargs["host"] == "192.168.1.8"
        assert kwargs["ssl_certfile"] == "fixture-only"
        assert kwargs["proxy_headers"] is False
        asyncio.run(check(app, "192.168.1.12", expect_feed=enabled))

    log.unlink()
    asyncio.run(check(apps[1][0], "192.168.1.12", expect_feed=False))
