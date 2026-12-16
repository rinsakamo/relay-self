"""Exact production composition, with no Uvicorn listener, certificate or network."""

import asyncio
import socket
from dataclasses import replace
from ipaddress import ip_interface

import pytest
import uvicorn

from relay_v02.console import serve_console
from relay_v02.console_chat import PaperChat, PublicLine
from relay_v02.console_login import set_password
from relay_v02.console_settings import LanEndpoint, console_endpoint, session_store
from relay_v02.paper_chat_log import PaperChatLog
from test_v02_b4_console_chat import FIXTURE, read, signed_cookie
from test_v02_b4_console_world import START, STOP, call
from test_v02_b4_owned_oracle import LINE, OracleWorld


@pytest.fixture
def capture(monkeypatch):
    starts = []

    def no_network(*_args, **_kwargs):
        pytest.fail("test tried to open a network listener")

    def serve(app, **settings):
        starts.append((app, settings))

    monkeypatch.setattr(uvicorn, "run", serve)
    monkeypatch.setattr(socket.socket, "bind", no_network)
    monkeypatch.setattr(socket.socket, "listen", no_network)
    # Stub only TLS validation for the existing configuration; no certificate
    # is read or created and none of these values are used by a server.
    monkeypatch.setattr(LanEndpoint, "tls", lambda _: {
        "ssl_certfile": "unused-synthetic-cert", "ssl_keyfile": "unused-synthetic-key",
    })
    return starts


def approved_config(tmp_path):
    endpoint = console_endpoint(dict(
        access="lan", address="192.168.77.10/24", cert="unused", key="unused", ca="unused",
    ), tmp_path)
    root, cfg = tmp_path / "stopped-self", tmp_path / "relay.toml"
    set_password(session_store(root, cfg), FIXTURE)
    return root, cfg, endpoint


def https_request(app, *, requester=b"192.168.77.11"):
    async def entry(scope, receive, send):
        headers = [
            (key, value.replace(b"localhost", b"192.168.77.10"))
            for key, value in scope["headers"]
        ]
        await app(dict(scope, client=(requester.decode(), 1357), headers=headers), receive, send)

    return entry


@pytest.mark.parametrize("enable", [False, True])
def test_actual_serve_entry_admits_only_explicit_owner_and_preserves_read_feed(tmp_path, capture, enable):
    async def case():
        root, cfg, endpoint = approved_config(tmp_path)
        f = OracleWorld()
        await f.running()

        async def log():
            return (PublicLine("Player", "synthetic public line"),)

        serve_console(
            root, cfg, 8765, lan=endpoint, paper_chat=PaperChat(lan=True, read=log),
            **({"owned_paper": f.world} if enable else {}),
        )
        ((app, settings),) = capture
        assert settings["host"] == "192.168.77.10" and settings["port"] == 8765
        assert settings["proxy_headers"] is False and settings["ssl_certfile"] == "unused-synthetic-cert"
        routed = https_request(app)
        cookie = await signed_cookie(routed)
        msg = {"text": LINE.text}
        assert (await read(routed, form=msg))[0] == 401
        assert (await read(routed, cookie=cookie, form=msg, origin=False))[0] == 403
        assert (await read(routed, cookie=cookie, form=msg, scheme="http"))[0] == 403
        assert (await read(https_request(app, requester=b"192.0.2.12"), cookie=cookie, form=msg))[0] == 403
        assert not f.issue_list
        for path in (START, STOP):
            assert (await call(routed, cookie, path, form={}))[0] == 404
        code, view = await read(routed, cookie=cookie)
        assert code == 200 and view["can_send"] is enable
        assert view["messages"] == [{"speaker": "Player", "text": "synthetic public line"}]
        assert await read(routed, cookie=cookie, form=msg) == (
            200, {"status": "ACCEPTED" if enable else "UNAVAILABLE"},
        )
        assert len(f.issue_list) == enable
        if enable:
            f.current = replace(f.current, status="STOPPING", players=None)
            assert await read(routed, cookie=cookie, form=msg) == (200, {"status": "REJECTED"})
        assert not root.exists() and len(f.issue_list) == enable

    asyncio.run(case())


def test_refuses_unowned_callbacks_and_owned_local_http_before_uvicorn(tmp_path, capture):
    root, cfg, endpoint = approved_config(tmp_path)
    f = OracleWorld()
    for values in (
        dict(owned_paper=f.world),
        dict(owned_paper=object(), lan=endpoint),
        dict(owned_paper=f.world, lan=endpoint, paper_chat=PaperChat(lan=False)),
        dict(lan=endpoint, paper_chat=PaperChat(
            lan=True, publish_owned=f.world.publish_oracle, allow_public_send=True,
        )),
        dict(lan=endpoint, paper_chat=PaperChat(
            lan=True, publish=lambda _: None, allow_public_send=True,
        )),
    ):
        with pytest.raises(ValueError, match="configured owner|authenticated HTTPS"):
            serve_console(root, cfg, 8765, **values)
    assert not capture
    serve_console(root, cfg, 8765)
    ((_, settings),) = capture
    assert settings["host"] == "127.0.0.1" and "ssl_certfile" not in settings


@pytest.mark.parametrize("address", ["198.51.100.12/24", "127.0.0.1/24", "192.168.77.255/24",
                                     "192.168.77.0/24", "10.1.2.3/12", "fd00::2/64"])
def test_direct_typed_endpoint_cannot_bypass_config_bind_validation(
    tmp_path, capture, monkeypatch, address,
):
    root, cfg, allowed = approved_config(tmp_path)
    forged = replace(allowed, address=ip_interface(address))

    def no_tls(_):
        pytest.fail("an invalid endpoint reached TLS validation")

    monkeypatch.setattr(LanEndpoint, "tls", no_tls)
    with pytest.raises(ValueError, match="private IPv4 address and home subnet"):
        serve_console(root, cfg, 8765, lan=forged, owned_paper=OracleWorld().world)
    assert not capture


def test_served_console_displays_the_real_unsigned_paper_shape_only(tmp_path, capture):
    async def case():
        root, cfg, endpoint = approved_config(tmp_path)
        f = OracleWorld()
        await f.running()
        logs = tmp_path / "world" / "logs"
        logs.mkdir(parents=True)
        logfile = logs / "latest.log"
        raw = (
            b"[16:23:00] [Async Chat Thread - #0/INFO]: [Not Secure] <D9Guest> paper readback\n"
            b"[16:23:01] [Server thread/INFO]: [Not Secure] <D9Guest> not public chat\n"
        )
        logfile.write_bytes(raw)
        serve_console(
            root, cfg, 8765, lan=endpoint, owned_paper=f.world,
            paper_chat=PaperChat(lan=True, read=PaperChatLog(logfile)),
        )
        routed = https_request(capture[0][0])
        assert (await read(routed))[0] == 401
        cookie = await signed_cookie(routed)
        code, view = await read(routed, cookie=cookie)
        assert code == 200 and view["read"] == "OK"
        assert view["messages"] == [{
            "speaker": "[Not Secure] <D9Guest>", "text": "paper readback",
        }]
        assert not f.issue_list and not root.exists() and logfile.read_bytes() == raw

    asyncio.run(case())


def test_serve_busy_is_a_definite_non_send(tmp_path, capture):
    async def case():
        root, cfg, endpoint = approved_config(tmp_path)
        f = OracleWorld()
        await f.running()
        in_flight = asyncio.Event()
        pending = asyncio.get_running_loop().create_future()
        complete = f.receipt

        def hold(_):
            in_flight.set()
            return pending

        f.receipt = hold
        serve_console(root, cfg, 8765, lan=endpoint, owned_paper=f.world)
        routed = https_request(capture[0][0])
        cookie = await signed_cookie(routed)
        first = asyncio.create_task(read(routed, cookie=cookie, form={"text": "first"}))
        await asyncio.wait_for(in_flight.wait(), 1)
        try:
            assert await read(routed, cookie=cookie, form={"text": "second"}) == (
                200, {"status": "BUSY"},
            )
            assert len(f.issue_list) == 1
        finally:
            request, = f.issue_list
            pending.set_result(complete(request).result())
            assert await first == (200, {"status": "ACCEPTED"})
        assert len(f.issue_list) == 1

    asyncio.run(case())
