"""Regression witnesses for the A4 and B4 post-review fixes."""

import asyncio
import errno
import json
from uuid import uuid4

import pytest

from relay_v02 import storage
from relay_v02.chat import Speech
from relay_v02.memory import memory
from test_v02_a2 import until
from test_v02_b4_chat import ChatBody, TraceChat, events, running, seen
from test_v02_b4_think import Structured, add, response


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "self"
    storage.create(path, "模擬", [])
    return path


def test_unreadable_directory_in_either_slot_cannot_block_other_generation(root):
    state = storage.restore(root)
    with memory(root, state.self_id) as db:
        state.save(db, state.snapshot())
    # Exercise the unreadable first slot as well as the initially missing case.
    (root / "save_a.json").unlink()
    (root / "save_a.json").mkdir()
    fallback = storage.restore(root)
    assert fallback.current == "save_b.json" and fallback.generation == 2
    assert fallback.unreadable_slots == {"save_a.json"}
    with memory(root, fallback.self_id) as db, pytest.raises(IsADirectoryError):
        fallback.save(db, fallback.snapshot())
    assert (root / "save_a.json").is_dir()
    assert storage.restore(root).generation == 2


@pytest.mark.parametrize("error", [errno.EIO, errno.EACCES])
@pytest.mark.parametrize("later", ["own-newer", "foreign", "gone"])
def test_unreadable_alternate_never_overwritten_without_identity_and_age_check(
    root, monkeypatch, error, later
):
    initial = storage.restore(root)
    old = (root / "save_a.json").read_bytes()
    alternate = root / "save_b.json"
    data = initial.snapshot()  # a newer generation than the readable A
    if later == "foreign":
        data["self_id"] = str(uuid4())
    alternate.write_text(json.dumps(data))
    original = alternate.read_bytes()
    read = storage.read_json

    def deny(path):
        if path == alternate:
            raise OSError(error, "injected local disk error")
        return read(path)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "read_json", deny)
        restored = storage.restore(root)
        assert restored.generation == 1 and restored.unreadable_slots == {"save_b.json"}

        class NoCommit:
            def commit(self):
                pytest.fail("uncertain target was not checked before committing Memory")

        with pytest.raises(OSError):
            restored.save(NoCommit(), restored.snapshot())
    assert alternate.read_bytes() == original and (root / "save_a.json").read_bytes() == old

    if later == "gone":
        alternate.unlink()
        with memory(root, restored.self_id) as db:
            restored.save(db, restored.snapshot())
        assert restored.unreadable_slots == set() and storage.restore(root).generation == 2
    else:
        message = "foreign Save Point" if later == "foreign" else "newer Save Point"
        with pytest.raises(ValueError, match=message):
            restored.save(NoCommit(), restored.snapshot())
        assert alternate.read_bytes() == original and (root / "save_a.json").read_bytes() == old
        if later == "foreign":
            with pytest.raises(ValueError, match="foreign Save Point"):
                storage.restore(root)
        else:
            assert storage.restore(root).generation == 2


def test_no_save_point_stops_and_metadata_io_is_not_treated_as_an_old_slot(root, monkeypatch):
    real = storage.read_json

    def only_metadata(path):
        if path.name in ("save_a.json", "save_b.json"):
            raise OSError(errno.EIO, "both slots unreadable")
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "read_json", only_metadata)
        with pytest.raises(ValueError, match="no valid Save Point"):
            storage.restore(root)

    def only_slots(path):
        if path.name == "self.json":
            raise PermissionError("identity unavailable")
        return real(path)

    monkeypatch.setattr(storage, "read_json", only_slots)
    with pytest.raises(PermissionError, match="identity unavailable"):
        storage.restore(root)


def test_next_l1_and_think_run_while_previous_chat_receipt_is_waiting(root):
    async def case():
        backend, body = TraceChat(choose="CHAT"), ChatBody()
        body.ack_gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        try:
            a = Speech(1, "赤い屋根を作ろう？", "A", "route-A")
            b = Speech(2, "青い壁を作ろう？", "B", "route-B")
            await seen(session, body, a)
            await until(lambda: len(body.sent) == 1)
            (a_run,) = session.execution.runs.values()
            await seen(session, body, a, b)
            # A is still awaiting receipt, while B already had a separate L1/THINK.
            await until(lambda: len(body.sent) == 2)
            assert a_run.ref.run_id in session.execution.runs
            assert not events(session, "RUN_ENDED")
            assert [s.speech for s in backend.thinks] == [a, b]
            assert [s[0].speech.route for s in body.sent] == ["route-A", "route-B"]
            assert len(backend.selects) == 2
            body.ack_gate.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert {r["speech_event"] for r in events(session, "RUN_ENDED")} == {1, 2}
        finally:
            body.ack_gate.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_cancelling_sent_chat_after_understanding_acceptance_is_unknown_not_rollback(root):
    async def case():
        backend, body = Structured(lambda _: response([add()])), ChatBody()
        body.ack_gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        try:
            await seen(session, body, Speech(1, "入口はこちら？", "A", "route-A"))
            await until(lambda: len(body.sent) == 1)
            (run_id,) = session.execution.runs
            assert session.individual.understanding.entries[0]["text"] == add()["text"]
            assert session.execution.cancel(run_id)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (terminal,) = events(session, "RUN_ENDED")
            assert terminal["reason"] == "CANCELLED_AFTER_DISPATCH"
            assert terminal["outcome"] == "UNKNOWN"
            assert terminal["understanding_update"] == "APPLIED"
            assert session.individual.understanding.entries[0]["text"] == add()["text"]
            assert not session.execution.cancel(run_id)
        finally:
            body.ack_gate.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert storage.restore(root).understanding.entries[0]["text"] == add()["text"]

    asyncio.run(case())
