"""Opt-in RC14/18 composition via ASGI, with no native transports or TLS listener."""

import asyncio
from dataclasses import replace
from ipaddress import IPv4Interface

import pytest

from relay_v02.console import app_for
from relay_v02.console_chat import PaperChat, PublicLine
from relay_v02.console_settings import LanEndpoint
from test_v02_b4_console_chat import login, read, signed_cookie
from test_v02_b4_console_world import START, STOP, call, stop_form
from test_v02_b4_owned_oracle import LINE, OracleWorld
from test_v02_b4_paper_tellraw import result
from test_v02_b4_paper_world import A


@pytest.mark.parametrize("seen", ["correlated", "empty_reply"])
def test_one_console_controller_owns_send_and_confirmed_stop_without_a_self(tmp_path, seen):
    async def run():
        f = OracleWorld()
        auth, _ = login(tmp_path)
        root, config = tmp_path / "no-self", tmp_path / "relay.toml"
        feed = []

        async def paper_log():
            return tuple(feed)

        grant = PaperChat(
            read=paper_log, publish_owned=f.world.publish_oracle, allow_public_send=True,
        )
        app = app_for(root, config, 8765, auth=auth, paper_chat=grant, paper_world=f.world)
        cookie = await signed_cookie(app)
        msg = {"text": LINE.text}
        assert await read(app, cookie=cookie, form=msg) == (200, {"status": "UNAVAILABLE"})
        assert (await call(app, cookie, START, form={}))[2] == {"status": "ACCEPTED"}
        assert await read(app, cookie=cookie, form=msg) == (200, {"status": "REJECTED"})
        assert not f.issue_list

        f.current = replace(f.current, status="RUNNING", players=frozenset({A}))
        if seen == "empty_reply":
            f.receipt = lambda _: result("")
        status = "UNKNOWN" if seen == "empty_reply" else "ACCEPTED"
        assert not root.exists()
        assert await read(app, cookie=cookie, form=msg) == (200, {"status": status})
        request, = f.issue_list
        assert request.source.instance == f.current.instance
        assert request.wire.startswith(b"minecraft:tellraw @a ")
        assert (await read(app, cookie=cookie))[1]["messages"] == []
        feed.append(PublicLine("Player", "hello from simulated Paper", "paper1"))
        assert (await read(app, cookie=cookie))[1]["messages"] == [
            {"speaker": "Player", "text": "hello from simulated Paper"},
        ]

        view = (await call(app, cookie))[2]
        assert view["can_shutdown"] and view["extra_confirmation"]
        assert (await call(app, cookie, STOP, form=stop_form(view)))[2]["status"] == "REJECTED"
        assert (await call(app, cookie, STOP, form=stop_form(view, extra=True)))[2] == {
            "status": "ACCEPTED",
        }
        assert await read(app, cookie=cookie, form=msg) == (200, {"status": "UNAVAILABLE"})
        assert len(f.starts) == len(f.stops) == len(f.issue_list) == 1
        assert not root.exists()

    asyncio.run(run())


def test_authenticated_lan_chat_can_share_owner_without_exposing_lifecycle(tmp_path):
    async def run():
        f = OracleWorld()
        await f.running()
        auth, _ = login(tmp_path)
        config = tmp_path / "relay.toml"
        lan = LanEndpoint(IPv4Interface("192.0.2.12/24"), config, config, config)
        grant = PaperChat(lan=True, publish_owned=f.world.publish_oracle, allow_public_send=True)
        app = app_for(tmp_path, config, 8765, auth=auth, lan=lan, paper_chat=grant)

        async def from_lan(scope, receive, send):
            headers = [(key, value.replace(b"localhost", b"192.0.2.12"))
                       for key, value in scope["headers"]]
            await app(dict(scope, client=("192.0.2.13", 1234), headers=headers), receive, send)

        cookie = await signed_cookie(from_lan)
        assert (await call(from_lan, cookie, START, form={}))[0] == 404
        assert (await call(from_lan, cookie, STOP, form={}))[0] == 404
        assert await read(from_lan, form={"text": LINE.text}) == (401, {"status": "LOGIN_REQUIRED"})
        assert await read(from_lan, cookie=cookie, form={"text": LINE.text}) == (
            200, {"status": "ACCEPTED"},
        )
        assert len(f.issue_list) == 1 and not f.stops

    asyncio.run(run())
