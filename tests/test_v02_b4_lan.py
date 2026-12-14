"""LAN configuration, device and credential tests. No real network listener."""

import asyncio
import getpass
import subprocess
import sys
from dataclasses import replace
from ipaddress import IPv4Interface

import pytest
import uvicorn

import test_v02_console_login as wire
from relay_v02 import cli
from relay_v02.console import app_for, serve_console
from relay_v02.console_auth import SessionStateError
from relay_v02.console_login import LOGIN, ConsoleLogin, set_password
from relay_v02.console_settings import console_endpoint, session_store

SETTINGS = dict(
    access="lan", address="192.168.1.8/24", cert="host.pem", key="host.key", ca="ca.pem"
)
FIXTURE = "fixture-only-十二文字"


@pytest.mark.parametrize(
    "value",
    [
        "0.0.0.0/0",
        "0.0.0.0/24",
        "192.168.1.255/24",
        "192.168.1.0/24",
        "10.0.0.1/8",
        "10.0.0.1",
        "1.1.1.1/24",
        "127.0.0.1/24",
        "fe80::1/64",
        "localhost",
    ],
)
def test_no_wildcard_public_loopback_or_overbroad_lan(tmp_path, value):
    with pytest.raises(ValueError):
        console_endpoint(dict(SETTINGS, address=value), tmp_path)


def test_default_loopback_no_proxy_trust_and_no_credentials_in_config(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    serve_console(tmp_path / "individual", tmp_path / "config", 8765)
    assert calls[0]["host"] == "127.0.0.1" and not calls[0]["proxy_headers"]
    for settings in (
        dict(access="local", address="10.1.0.2/24"),
        dict(SETTINGS, password="bad"),
        dict(access="lan"),
        dict(SETTINGS, cert=False),
    ):
        with pytest.raises(ValueError):
            console_endpoint(settings, tmp_path)
    with pytest.raises(ValueError, match="outside"):
        session_store(tmp_path, tmp_path / "relay.toml")


def test_password_rotation_revokes_all_even_for_an_existing_console(tmp_path, monkeypatch):
    config = tmp_path / "relay.toml"
    config.write_text('directory="individual"\n')
    sessions = session_store(tmp_path / "individual", config)
    with pytest.raises(SessionStateError, match="set the Console password"):
        ConsoleLogin(sessions)
    with pytest.raises(ValueError):
        set_password(sessions, "short")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys, "argv", ["relay", "console-password", "--config", str(config)])
    monkeypatch.setattr(getpass, "getpass", lambda _: FIXTURE)
    assert cli.main() == 0
    stored = sessions.directory / "password.json"
    assert stored.stat().st_mode & 0o777 == 0o600
    assert FIXTURE not in stored.read_text()
    assert not (tmp_path / "individual").exists()

    async def case():
        login = ConsoleLogin(sessions)
        app = app_for(tmp_path / "individual", config, 8765, auth=login)
        old = wire.token((await wire.http(app, LOGIN, form={"password": FIXTURE}))[1])
        assert (await wire.http(app, wire.STATUS, cookie=old))[0] == 200
        set_password(sessions, "second-fixture-only")
        assert (await wire.http(app, wire.STATUS, cookie=old))[0] == 401
        assert (await wire.http(app, LOGIN, form={"password": FIXTURE}))[0] == 401
        fresh = wire.token(
            (await wire.http(app, LOGIN, form={"password": "second-fixture-only"}))[1]
        )
        assert (await wire.http(app, wire.STATUS, cookie=fresh))[0] == 200
        monkeypatch.setattr(sys, "argv", ["relay", "console-revoke-all", "--config", str(config)])
        assert cli.main() == 0
        assert (await wire.http(app, wire.STATUS, cookie=fresh))[0] == 401

    asyncio.run(case())


def test_lan_requires_matching_direct_peer_host_and_https(tmp_path, monkeypatch):
    lan = console_endpoint(SETTINGS, tmp_path)
    root = tmp_path / "individual"
    config = tmp_path / "relay.toml"
    sessions = session_store(root, config)
    set_password(sessions, FIXTURE)
    with pytest.raises(ValueError, match="authentication"):
        app_for(root, config, 8765, lan=lan)
    app = app_for(root, config, 8765, lan=lan, auth=ConsoleLogin(sessions))

    def from_peer(ip):
        async def wrapper(scope, receive, send):
            scope["client"] = (ip, 1234)
            scope["headers"].append((b"x-forwarded-for", b"192.168.1.99"))
            await app(scope, receive, send)

        return wrapper

    async def case():
        local = from_peer("192.168.1.9")
        assert (await wire.http(local, wire.STATUS))[0] == 403  # localhost Host
        monkeypatch.setattr(wire, "HOST", "192.168.1.8:8765")
        for foreign in ("10.0.0.1", "192.168.2.1", "192.168.1.255", "invalid", "127.0.0.1"):
            assert (await wire.http(from_peer(foreign), wire.STATUS))[0] == 403
        assert (await wire.http(app, wire.STATUS))[0] == 403  # no direct peer
        assert (await wire.http(local, wire.STATUS, scheme="http"))[0] == 403
        assert (await wire.http(local, wire.STATUS))[0] == 401
        cookie = wire.token((await wire.http(local, LOGIN, form={"password": FIXTURE}))[1])
        assert (await wire.http(local, wire.STATUS, cookie=cookie))[0] == 200

    asyncio.run(case())


def test_tls_preflight_checks_ca_ip_and_private_key_before_listener(tmp_path, monkeypatch):
    def openssl(*args):
        subprocess.run(
            ["openssl", *args],
            cwd=tmp_path,
            check=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )

    config = tmp_path / "relay.toml"
    root = tmp_path / "individual"
    lan = console_endpoint(SETTINGS, tmp_path)
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    with pytest.raises(SessionStateError):
        serve_console(root, config, 8765, lan=lan)
    set_password(session_store(root, config), FIXTURE)
    with pytest.raises(OSError):
        serve_console(root, config, 8765, lan=lan)
    openssl(
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "1",
        "-subj",
        "/CN=Test CA",
        "-keyout",
        "ca.key",
        "-out",
        "ca.pem",
    )
    openssl(
        "req",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        "/CN=Fixture",
        "-keyout",
        "host.key",
        "-out",
        "host.csr",
    )
    (tmp_path / "extensions").write_text(
        "subjectAltName=IP:192.168.1.8\nextendedKeyUsage=serverAuth\n"
    )
    openssl(
        "x509",
        "-req",
        "-days",
        "1",
        "-CA",
        "ca.pem",
        "-CAkey",
        "ca.key",
        "-CAcreateserial",
        "-in",
        "host.csr",
        "-out",
        "host.pem",
        "-extfile",
        "extensions",
    )
    lan.key.chmod(0o640)
    with pytest.raises(SessionStateError):
        serve_console(root, config, 8765, lan=lan)
    lan.key.chmod(0o600)
    for bad in (
        replace(lan, key=tmp_path / "ca.key"),
        replace(lan, address=IPv4Interface("192.168.1.9/24")),
    ):
        with pytest.raises(ValueError):
            serve_console(root, config, 8765, lan=bad)
    assert not calls
    serve_console(root, config, 8765, lan=lan)
    (options,) = calls
    assert options["host"] == "192.168.1.8" and options["port"] == 8765
    assert options["ssl_certfile"] == str(lan.cert) and options["ssl_keyfile"] == str(lan.key)
    assert not options["proxy_headers"] and not options["access_log"]


def test_password_and_device_scope_is_per_config_and_individual(tmp_path, monkeypatch):
    a, b = tmp_path / "home.toml", tmp_path / "dev.toml"
    a.write_text('directory="home"\nworld="bad"\n[console]\naccess="lan"\n')
    b.write_text('directory="dev"\n')
    home = session_store(tmp_path / "home", a)
    dev = session_store(tmp_path / "dev", b)
    assert home.directory != dev.directory
    assert session_store(tmp_path / "dev", a).directory != home.directory
    assert session_store(tmp_path / "home", b).directory != home.directory
    set_password(home, FIXTURE)
    with pytest.raises(SessionStateError):
        ConsoleLogin(dev)
    set_password(dev, "separate-fixture")
    own, other = home.issue(), dev.issue()
    resumed = session_store(tmp_path / "home", a)
    assert resumed.verify(own) and not dev.verify(own)
    monkeypatch.setattr(sys, "argv", ["relay", "console-revoke-all", "--config", str(a)])
    assert cli.main() == 0
    assert not home.verify(own) and dev.verify(other)
