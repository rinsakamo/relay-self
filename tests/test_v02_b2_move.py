"""B2 core verification without native subprocess, GPU, or actual game actions."""

import asyncio
import json
import sqlite3
from dataclasses import replace
from itertools import count
from types import SimpleNamespace

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.python_protocol import (
    MineflayerEffectResult,
    MineflayerObservation,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_move import (
    ExclusiveMineflayerMoveTransport,
    MoveHold,
    MoveJournal,
    _validate_evidence,
    issue_move_dev,
)
from relay_v02.plugins import Ref
from test_mineflayer_process_session import observation_line

REF = Ref("self", "runtime", "run", "request-1")
NATIVE = "native"


class Observer:
    def __init__(self, path, *, failure=None):
        self.path = path
        self.failure = failure
        self.events = []
        self.sequence = 0
        self.started_at = None

    async def probe(self, request):
        self.events.append(("probe", request))
        self.sequence += 1
        index = int(request.rsplit(":", 1)[1]) if ":after:" in request else None
        body = json.loads(observation_line())
        body.update(seq=self.sequence, kind="probe", session_id=NATIVE, request_id=request)
        body["snapshot"]["time"]["time_of_day"] = 100 if index is None else 106 + 8 * index
        x = 0.0 if index is None else 0.25
        if index == 1 and self.failure == "drift":
            x = 0.5  # A return to 0.25 makes 0.5 blocks cumulative, not net zero.
        if index is not None and self.failure == "l22":
            # L22 measured successive post-release displacements; timing is synthetic.
            deltas = (0.2067991611, 0.0282194116, 0.0054415641, 0.0, 0.0, 0.0)
            x += sum(deltas[:index])
            body["snapshot"]["time"]["time_of_day"] = 106 + 20 * (index // 20)
        if index is not None and self.failure == "frozen":
            body["snapshot"]["time"]["time_of_day"] = 106
        if index is not None and self.failure == "creep":
            x += index * 0.0005
        if index is not None and self.failure == "late" and index >= 13:
            x += 0.07
        if index == 2 and self.failure == "cancel-settling":
            raise asyncio.CancelledError
        if index == 0 and self.failure == "initial-clock-regression":
            body["snapshot"]["time"]["time_of_day"] = 99
        if index == 1 and self.failure == "clock-regression":
            body["snapshot"]["time"]["time_of_day"] = 105
        if index == 1 and self.failure == "foreign":
            body["session_id"] = "other"
        body["snapshot"]["position"]["x"] = x
        event = parse_mineflayer_line(json.dumps(body))
        assert isinstance(event, MineflayerObservation)
        return event

    async def pulse(self, action_id, control, milliseconds):
        assert rows(self.path) == [(REF.request_id, "PREPARED_UNRESOLVED", None)]
        assert milliseconds == 200
        self.events.append(("start", action_id, control))
        self.started_at = asyncio.get_running_loop().time()
        self.sequence += 1
        if self.failure == "lost":
            raise ConnectionError("lost START ACK")
        if self.failure == "cancel":
            raise asyncio.CancelledError
        return MineflayerEffectResult(
            NATIVE, self.sequence, action_id, "set_control", "applied", None
        )

    async def stop(self, action_id):
        self.events.append(("stop", action_id))
        if self.failure not in ("lost", "cancel", "cancel-sleep"):
            # Model native START's immediate admission ACK: owner must leave time before STOP.
            assert asyncio.get_running_loop().time() - self.started_at >= 0.19
        self.sequence += 1
        if self.failure == "wrong-stop":
            action_id = "wrong"
        return MineflayerEffectResult(
            NATIVE, self.sequence, action_id, "clear_controls", "applied", None
        )


def rows(path):
    with sqlite3.connect(path) as db:
        return db.execute("SELECT request_id,state,evidence FROM moves").fetchall()


def run(body, journal, ref=REF):
    return asyncio.run(
        issue_move_dev(
            body, journal, ref, runtime_session="runtime", native_session=NATIVE, control="forward"
        )
    )


def test_journal_commits_before_start_then_only_matching_stop_and_settling_close(tmp_path):
    path = tmp_path / "move.sqlite3"
    journal = MoveJournal.create(path, "self")
    body = Observer(path)
    result = run(body, journal)
    assert result.displacement == 0.25
    assert body.events[:5] == [
        ("probe", "request-1:before"),
        ("start", "request-1:start", "forward"),
        ("stop", "request-1:stop"),
        ("probe", "request-1:after:0"),
        ("probe", "request-1:after:1"),
    ]
    [(req, state, raw)] = rows(path)
    assert req == REF.request_id and state == "NATIVE_MOVE_SETTLED"
    proof = json.loads(raw)
    assert len(proof["after"]) >= 3
    assert proof["after"][-1]["id"] == f"request-1:after:{len(proof['after']) - 1}"
    assert proof["observed_monotonic_ns"][-1] - proof["observed_monotonic_ns"][0] >= 800_000_000
    replay = Observer(path)
    with pytest.raises(MoveHold, match="repeated"):
        run(replay, MoveJournal(path, "self"))
    assert replay.events == [("probe", "request-1:before")]


@pytest.mark.parametrize(
    ("mode", "error", "message"),
    [
        ("lost", ConnectionError, None),
        ("cancel", asyncio.CancelledError, None),
        ("drift", MoveHold, r"coast exceeded at seq 6: 0\.5 blocks"),
        ("cancel-settling", asyncio.CancelledError, None),
        ("clock-regression", MoveHold, "settling clock regressed at seq 5: 48106 → 48105"),
        ("initial-clock-regression", MoveHold, "settling clock regressed at seq 4: 48100 → 48099"),
        ("wrong-stop", MoveHold, None),
        ("foreign", MoveHold, None),
    ],
)
def test_unknown_or_disputed_move_stays_held_after_process_reopen(tmp_path, mode, error, message):
    path = tmp_path / "move.sqlite3"
    journal = MoveJournal.create(path, "self")
    body = Observer(path, failure=mode)
    with pytest.raises(error, match=message):
        run(body, journal)
    assert rows(path) == [(REF.request_id, "PREPARED_UNRESOLVED", None)]
    assert sum(event[0] == "stop" for event in body.events) == 1

    fresh = Observer(path)
    with pytest.raises(MoveHold, match="unresolved"):
        run(fresh, MoveJournal(path, "self"), Ref("self", "runtime", "new-run", "request-2"))
    assert fresh.events == [("probe", "request-2:before")]


def test_missing_foreign_and_stale_journal_never_emit_effect(tmp_path):
    path = tmp_path / "move.sqlite3"
    a = Observer(path)
    with pytest.raises(sqlite3.Error):
        run(a, MoveJournal(path, "self"))
    assert not path.exists() and a.events == [("probe", "request-1:before")]
    MoveJournal.create(path, "other")
    b = Observer(path)
    with pytest.raises(MoveHold, match="foreign"):
        run(b, MoveJournal(path, "self"))
    assert all(event[0] == "probe" for event in b.events)
    with pytest.raises(MoveHold, match="attachment"):
        run(b, MoveJournal(path, "self"), Ref("self", "old", "run", "new-req"))


def test_cancel_during_admitted_pulse_skips_wait_and_keeps_hold(tmp_path):
    path = tmp_path / "move.sqlite3"
    journal = MoveJournal.create(path, "self")

    async def case():
        admitted = asyncio.Event()

        class Signaled(Observer):
            async def pulse(self, *args):
                ack = await super().pulse(*args)
                admitted.set()
                return ack

        body = Signaled(path, failure="cancel-sleep")
        task = asyncio.create_task(
            issue_move_dev(
                body,
                journal,
                REF,
                runtime_session="runtime",
                native_session=NATIVE,
                control="forward",
            )
        )
        await asyncio.wait_for(admitted.wait(), 1)
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert body.events[-1] == ("stop", "request-1:stop")

    asyncio.run(case())
    assert rows(path) == [(REF.request_id, "PREPARED_UNRESOLVED", None)]


def test_native_stop_ignores_only_the_correlated_late_start_ack():
    class FakeChild:
        started = SimpleNamespace(session_id=NATIVE)

        def __init__(self, late):
            self.sent = []
            self.output = iter(
                [
                    MineflayerEffectResult(NATIVE, 2, late, "set_control", "applied", None),
                    MineflayerEffectResult(NATIVE, 3, "id:stop", "clear_controls", "applied", None),
                ]
            )

        async def send_clear_controls(self, action_id):
            self.sent.append(action_id)

        async def receive(self):
            return next(self.output)

    async def case():
        child = FakeChild("id:start")
        assert (await ExclusiveMineflayerMoveTransport(child).stop("id:stop")).seq == 3
        assert child.sent == ["id:stop"]
        wrong = FakeChild("foreign:start")
        with pytest.raises(MoveHold, match="unexpected"):
            await ExclusiveMineflayerMoveTransport(wrong).stop("id:stop")
        assert wrong.sent == ["id:stop"]

    asyncio.run(case())


def fast_probes(monkeypatch):
    # Scale only the CPU fixture. The real 200 ms pulse/STOP sequence is untouched.
    real_sleep = asyncio.sleep

    async def sleep(delay):
        await real_sleep(0 if delay == 0.05 else delay)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1, 50_000_000).__next__)


def test_l22_coast_then_sparse_clock_full_quiet_windows_and_replay(tmp_path, monkeypatch):
    fast_probes(monkeypatch)
    path = tmp_path / "move.sqlite3"
    proof = run(Observer(path, failure="l22"), MoveJournal.create(path, "self"))
    assert len(proof.after) == 41  # two 20-tick update_time steps
    saved = json.loads(rows(path)[0][2])
    assert len(saved["after"]) == 41
    assert saved["quiet_start_seq"] == proof.after[3].seq
    assert saved["quiet_mid_seq"] == proof.after[20].seq
    assert proof.displacement == pytest.approx(0.4904601368)
    # A short suffix after real motion cannot borrow ticks/time from the coast.
    with pytest.raises(MoveHold, match="windows incomplete"):
        _validate_evidence(
            REF, NATIVE, replace(proof, after=proof.after[:-1], observed_ns=proof.observed_ns[:-1])
        )
    with pytest.raises(MoveHold, match="monotonic"):
        _validate_evidence(REF, NATIVE, replace(proof, stop_ack_ns=proof.observed_ns[0]))
    with pytest.raises(MoveHold, match="deadline"):
        _validate_evidence(
            REF, NATIVE, replace(proof, observed_ns=(*proof.observed_ns[:-1], 4_000_000_000))
        )


@pytest.mark.parametrize(
    ("mode", "message", "count_after"),
    [
        ("frozen", "windows incomplete", 60),
        ("creep", "windows incomplete", 60),
        ("late", "settling drift", 14),
    ],
)
def test_no_quiet_suffix_never_admits_reissue(tmp_path, monkeypatch, mode, message, count_after):
    fast_probes(monkeypatch)
    path = tmp_path / "move.sqlite3"
    body = Observer(path, failure=mode)
    with pytest.raises(MoveHold, match=message):
        run(body, MoveJournal.create(path, "self"))
    assert rows(path) == [(REF.request_id, "PREPARED_UNRESOLVED", None)]
    assert sum(":after:" in event[1] for event in body.events) == count_after
    assert sum(event[0] == "stop" for event in body.events) == 1
    fresh = Observer(path)
    with pytest.raises(MoveHold, match="unresolved"):
        run(fresh, MoveJournal(path, "self"), Ref("self", "runtime", "new-run", "request-2"))
    assert fresh.events == [("probe", "request-2:before")]
