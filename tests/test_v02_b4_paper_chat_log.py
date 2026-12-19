"""RC18 file fixtures and the real PaperChat port. No log discovery, server or listener."""

import asyncio
import os
from pathlib import Path

import pytest

from relay_v02.console import app_for
from relay_v02.console_chat import PaperChat, PublicLine
from relay_v02.paper_chat_log import PaperChatLog
from test_v02_b4_console_chat import login, read, signed_cookie

START = b"[23:59:59] [Async Chat Thread - #0/INFO]: "
LINE = START + b"<Rin_1> hello\n"


@pytest.fixture
def log(tmp_path):
    path = tmp_path / "world" / "logs" / "latest.log"
    path.parent.mkdir(parents=True)
    return path


def snapshot(path):
    return asyncio.run(PaperChat(read=PaperChatLog(path)).snapshot())


def test_constructor_is_syntax_only_and_never_selects_an_arbitrary_file(log, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", lambda *a, **kw: pytest.fail("premature open"))
        reader = PaperChatLog(log)
        assert str(log) not in repr(reader)
        for invalid in (
            str(log),
            Path("world/logs/latest.log"),
            Path("/logs/latest.log"),
            Path("/old/../world/logs/latest.log"),
            log.with_name("server.properties"),
            log.with_name("old.log.gz"),
            log.parent.parent / "latest.log",
            Path("/world\0/logs/latest.log"),
            Path("//host/logs/latest.log"),
        ):
            with pytest.raises(ValueError):
                PaperChatLog(invalid)
    assert snapshot(log)["read"] == "UNAVAILABLE"
    assert not log.exists()


def test_only_supported_display_shape_no_signed_identity_or_special_role(log, caplog):
    body = "こんにちは　今どこ？"
    log.write_bytes(
        LINE
        + b"[00:00:00] [Async Chat Thread - #72/INFO]: <Oracle> "
        + body.encode()
        + b"\r\n"
        + START
        + b"<Player> [Oracle] <script>text only</script>\n"
    )
    rows = asyncio.run(PaperChatLog(log)())
    assert rows == (
        PublicLine("<Rin_1>", "hello"),
        PublicLine("<Oracle>", body),
        PublicLine("<Player>", "[Oracle] <script>text only</script>"),
    )
    assert snapshot(log) == dict(
        management="UNAVAILABLE",
        read="OK",
        can_send=False,
        messages=[row.display() for row in rows],
    )
    assert rows[1].display()["text"] == body.replace("　", " ")
    assert body not in caplog.text


def test_literal_paper_warning_survives_as_unverified_display_only(log):
    # Build 60, default async renderer; this is a format fixture, not a server receipt.
    label = "[Not Secure] <ABCDEFGHIJKLMNOP>"
    row = START + f"{label} こんにちは\n".encode()
    other = START + b"<A> [Not Secure] <Oracle> hello\n"
    log.write_bytes(row + other + row[:-1])
    expected = [
        dict(speaker=label, text="こんにちは"),
        dict(speaker="<A>", text="[Not Secure] <Oracle> hello"),
    ]
    assert snapshot(log)["messages"] == expected
    with log.open("ab") as out:
        out.write(b"\r\n")
    complete = snapshot(log)
    assert complete["messages"] == expected + expected[:1]
    assert snapshot(log) == complete  # Polling is not a new message.


def test_no_server_private_decorated_or_malformed_fallback(log):
    log.write_bytes(
        b"".join(
            (
                LINE.replace(b"Async Chat Thread - #0", b"Server thread"),
                LINE.replace(b"Async Chat Thread - #0", b"RCON Client"),
                LINE.replace(b"23:59:59", b"24:00:00"),
                LINE.replace(b"INFO", b"WARN"),
                LINE.replace(b"#0", b"#-1"),
                b"[23:59:59 INFO]: <Player> terminal\n",
                b"plugin " + LINE,
                START + b"[Not secure] <Player> ignore\n",
                START + b"[Not Secure]  <Player> ignore\n",
                START + b"[Not Secure] [Not Secure] <Player> ignore\n",
                START + b"[Not Secure] [Team] <Player> private\n",
                START + b"[Not Secure] [Oracle] ignore\n",
                START + b"[Not Secure] <Player>  /tell secret\n",
                START + b"[Not Secure] <Player> \x1b[31mcolor\n",
                START + "[未署名] <Player> ignore\n".encode(),
                START + "[Not Secure] <Player> x\u202ey\n".encode(),
                b"[23:59:59] [Server thread/INFO]: [Not Secure] <Player> private\n",
                START + b"[Plugin] <Player> ignore\n",
                START + b"[Oracle] ignore\n",
                START + b"Player issued server command: /tell friend private\n",
                START + b"[Blue] <Player> private\n",
                START + b"<A B> decorated\n",
                START + b"<" + b"x" * 17 + b"> too long\n",
                START + b"<A>   /tell secret\n",
                START + b"<A>  \n",
                START + b"<A> x\x00y\n",
                START + b"<A> x\ry\n",
                START + b"<A> \xffbad\n",
                START + b"<A> \x1b[31mcolor\n",
                START + "<A> §lcolor\n".encode(),
                START + "<A> x\u202ey\n".encode(),
                START + b"<A> " + b"x" * 257 + b"\n",
                START + b"<A> " + "😀".encode() * 129 + b"\n",
            )
        )
    )
    assert snapshot(log)["messages"] == []
    with log.open("ab") as out:
        out.write(START + b"<A> " + "日".encode() * 256 + b"\n" + LINE)
    assert [m["text"] for m in snapshot(log)["messages"]] == ["日" * 256, "hello"]


def test_complete_lines_only_partial_and_rotation_never_appended_twice(log):
    reader = PaperChat(read=PaperChatLog(log))
    assert asyncio.run(reader.snapshot())["read"] == "UNAVAILABLE"
    log.write_bytes(b"")
    assert asyncio.run(reader.snapshot())["messages"] == []
    log.write_bytes(LINE * 2 + START + b"<Late> " + "夜".encode()[:2])
    two = asyncio.run(reader.snapshot())
    assert len(two["messages"]) == 2 and two["messages"][0] == two["messages"][1]
    with log.open("ab") as out:
        out.write("夜".encode()[2:] + b"\r")
    assert asyncio.run(reader.snapshot()) == two
    with log.open("ab") as out:
        out.write(b"\n")
    assert asyncio.run(reader.snapshot())["messages"][-1] == dict(speaker="<Late>", text="夜")
    log.rename(log.with_name("old.log"))
    assert asyncio.run(reader.snapshot())["read"] == "UNAVAILABLE"
    log.write_bytes(LINE)
    assert asyncio.run(reader.snapshot())["messages"] == two["messages"][:1]


def test_one_bounded_tail_newest_fifty_ordered_no_fake_key(log, monkeypatch):
    rows = [START + f"<P> {i}\n".encode() for i in range(71)]
    log.write_bytes(b"x" * 500_000 + b"\n" + b"other\n".join(rows) + LINE[:-1])
    observed = []
    pread = os.pread

    def counted(fd, count, offset):
        observed.append((count, offset))
        return pread(fd, count, offset)

    monkeypatch.setattr(os, "pread", counted)
    view = snapshot(log)
    assert [m["text"] for m in view["messages"]] == [str(i) for i in range(21, 71)]
    assert "first" not in view and observed == [(65537, log.stat().st_size - 65537)]


def test_tail_cut_cannot_promote_inside_of_a_system_log_to_chat(log):
    for boundary, count in [(b"!", 1), (b"\n", 2)]:
        log.write_bytes(b"ignored" + boundary + LINE + LINE + b"x" * (65536 - 2 * len(LINE)))
        assert len(snapshot(log)["messages"]) == count


@pytest.mark.parametrize("kind", ["file", "logs", "ancestor", "hardlink", "fifo", "directory"])
def test_no_follow_or_opening_special_files(log, kind, monkeypatch):
    target = log.parent.parent.parent / "fixture"
    if kind == "hardlink":
        target.write_bytes(LINE)
        os.link(target, log)
    elif kind == "fifo":
        os.mkfifo(log)
    elif kind == "directory":
        log.mkdir()
    else:
        log.write_bytes(LINE)
        moved = {"file": log, "logs": log.parent, "ancestor": log.parent.parent}[kind]
        moved.rename(target)
        moved.symlink_to(target)
    monkeypatch.setattr(os, "pread", lambda *args: pytest.fail("unsafe read"))
    assert snapshot(log)["read"] == "UNAVAILABLE"


@pytest.mark.parametrize("change", ["replace", "parent", "short", "append", "truncate"])
def test_raced_read_returns_no_old_or_mixed_contents(log, monkeypatch, change):
    log.write_bytes(LINE)
    pread = os.pread

    def racing(*args):
        old = pread(*args)
        if change == "replace":
            log.rename(log.with_name("old"))
            log.write_bytes(LINE)
        elif change == "parent":
            log.parent.rename(log.parent.with_name("old"))
            log.parent.mkdir()
            log.write_bytes(LINE)
        elif change == "short":
            return old[:-1]
        elif change == "append":
            with log.open("ab") as out:
                out.write(LINE)
        else:
            log.write_bytes(b"")
        return old

    monkeypatch.setattr(os, "pread", racing)
    view = snapshot(log)
    assert view["read"] == "UNAVAILABLE" and not view["messages"]


@pytest.mark.parametrize("label", ["<Rin_1>", "[Not Secure] <Rin_1>"])
def test_authenticated_ordinary_console_entry_is_display_only(tmp_path, log, label):
    auth, sessions = login(tmp_path)
    app = app_for(
        tmp_path / "no-self",
        tmp_path / "unused",
        8765,
        auth=auth,
        paper_chat=PaperChat(read=PaperChatLog(log)),
    )
    line = START + f"{label} hello\n".encode()
    log.write_bytes(b"[10:00:00] [Server thread/INFO]: private\n" + line)

    async def case():
        assert (await read(app))[0] == 401
        cookie = await signed_cookie(app)
        status, view = await read(app, cookie=cookie, query=b"first=not_a_path")
        assert status == 200 and view["messages"] == [dict(speaker=label, text="hello")]
        assert not view["can_send"] and view["management"] == "UNAVAILABLE"
        assert await read(app, cookie=cookie, form={"text": "x"}) == (
            200,
            {"status": "UNAVAILABLE"},
        )
        sessions.revoke_all()
        assert (await read(app, cookie=cookie))[0] == 401

    asyncio.run(case())
    assert log.read_bytes().endswith(line) and not (tmp_path / "no-self").exists()
