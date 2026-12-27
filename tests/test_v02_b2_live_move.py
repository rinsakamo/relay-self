"""Ordinary L1→Execution→Action→one synthetic native reader→Perception→Continuity."""

import asyncio
import json
from dataclasses import replace
from itertools import count
from types import SimpleNamespace

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerEffectResult,
    MineflayerLaunchConfig,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_move import MoveHold, MoveJournal
from adapters.mineflayer.v02_return import RouteFix, ShelterReadback, ShelterReturn, TravelEstimate
from relay_v02.plugins import MockBackend, Ref
from relay_v02.storage import create, restore
from test_mineflayer_process_session import observation_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_move import rows

CONFIG = MineflayerLaunchConfig(port=25579, username="RelayTrial", version="1.21.8")


class ScriptedChild:
    def __init__(self, journal):
        self.journal = journal
        self.started = SimpleNamespace(session_id="native", seq=0, config=CONFIG)
        self.inbox, self.readers, self.sent = asyncio.Queue(), set(), []
        self.process_returncode = None
        self.seq = self.tick = 0
        self.day_start = 100
        self.x = 0
        self.food = 20
        self.health = 20
        self.bread = 1
        self.spawned = False
        self.probes = []
        self.mode = "ok"
        self.emit("spawn")

    def emit(self, kind, request_id=None):
        self.seq += 1
        data = json.loads(observation_line())
        data.update(session_id="native", seq=self.seq, kind=kind)
        if kind == "spawn":
            self.spawn_seq = self.seq
        data["snapshot"].update(
            health=self.health,
            readiness=dict(hand=True, nearby=True),
            actor=dict(entity_id=10, spawn_seq=self.spawn_seq),
            food=self.food,
            inventory=[dict(name="bread", slot=9, count=self.bread)] if self.bread else [],
        )
        clock = self.day_start + self.tick
        data["snapshot"]["time"].update(time_of_day=clock, is_day=clock < 13000)
        data["snapshot"]["position"]["x"] = self.x
        if request_id:
            data["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(data)))

    async def receive(self):
        if self.spawned:
            self.readers.add(asyncio.current_task())
        item = await self.inbox.get()
        self.spawned = True
        return item

    async def shutdown(self):
        self.process_returncode = 0
        return 0

    async def terminate(self):
        if self.process_returncode is None:
            self.process_returncode = -15
        return self.process_returncode

    def ack(self, key, kind):
        self.seq += 1
        result = MineflayerEffectResult("native", self.seq, key, kind, "applied", None)
        self.inbox.put_nowait(result)

    async def send_observe(self, key):
        self.probes.append(key)
        if ":after:" in key:
            index = int(key.rsplit(":", 1)[1])
            # Same aggregate coast as the WSL trial. Ticks/timestamps are synthetic.
            self.x = 0.626907 if index == 0 else 0.857170
            if self.mode == "blocked":
                self.x = 0
            self.tick += 20
        self.emit("probe", key)

    async def send_set_control(self, key, **fields):
        assert rows(self.journal.path) == [(key.split(":")[0], "PREPARED_UNRESOLVED", None)]
        assert fields.pop("remaining") > 0
        assert fields == dict(control="forward", state=True, pulse_ms=200, witness=self.probes[-1])
        self.sent.append(("start", key))
        self.ack(key, "set_control")

    async def send_clear_controls(self, key, *, witness):
        assert witness == self.probes[-1]
        self.sent.append(("stop", key))
        self.ack(key, "clear_controls")


def shelter_sample(row, *, site="known-home", remaining=2.0, present=False, ticks=900):
    # These are two independent, scripted owner inputs for the accepted row.
    return (
        ShelterReadback(
            "fixture-world", "overworld", row.session_id, row.seq, row.request_id,
            row.snapshot.actor, site, True, present,
        ),
        TravelEstimate(site, "forward", remaining, ticks, "observed-fixture-travel"),
    )


def make_body(root, monkeypatch, route=None):
    self_id = create(root, "fixture", [])
    journal = MoveJournal.create(root / "world.sqlite3", self_id)
    child = ScriptedChild(journal)
    child.emit("time")  # First qualified clock is after admission, not the spawn cache.

    async def launch(*a, **kw):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    times = count(1_000_000_000, 220_000_000)
    monkeypatch.setattr(v02_move, "monotonic_ns", times.__next__)

    def home(row):
        remaining = 1.05 - row.snapshot.position.x
        return shelter_sample(row, remaining=remaining, present=row.snapshot.position.x > 0.8)

    return child, LiveBody(
        CONFIG, journal=journal, operations=frozenset({"MOVE"}),
        route=ShelterReturn("fixture-world", "overworld", 1100, 100, route or home),
    )


@pytest.mark.parametrize("mode", ["ok", "blocked"])
def test_two_acks_are_not_a_move_outcome_and_final_probe_reaches_context(
    tmp_path, monkeypatch, mode
):
    root = tmp_path / "self"
    child, body = make_body(root, monkeypatch)
    child.mode = mode

    async def case():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            (event,) = events(session, "RUN_ENDED")
            assert [s[0] for s in child.sent] == ["start", "stop"]
            assert len(child.readers) == 1
            assert event["outcome"] == ("SUCCESS" if mode == "ok" else "FAILED")
            trace = event["native_evidence"]
            assert trace["before"] < trace["ack"] < trace["stop"] < trace["after"]
            assert session.perception.sequence == trace["after"]
            # 1 → 0 changed the number, not the risk or the blocked route.
            if mode == "blocked":
                assert session.perception.get("ReturnMargin").state.value == 0
            assert rows(body.journal.path)[0][1] == "NATIVE_MOVE_SETTLED"
            assert session.perception.get("AtShelter").state.value == int(mode == "ok")
            assert body.journal.ready() and not session.execution.runs
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
        assert body.restart_safe and child.process_returncode == 0
        assert restore(root).continuity.recent()[0]["payload"]["native_evidence"] == trace

    asyncio.run(case())


def test_stale_route_and_foreign_session_cannot_issue_and_unresolved_prevents_attachment(
    tmp_path, monkeypatch
):
    root = tmp_path / "self"
    def stale(row):
        witness, route = shelter_sample(row)
        return replace(witness, sequence=row.seq - 1), route

    child, body = make_body(root, monkeypatch, stale)
    ref = Ref(body.journal.self_id, "current", "run", "request")

    async def case():
        await body.connect(ref.self_id, "current")
        await body.observe()
        await body.observe()
        assert (await body.operate("MOVE", "shelter", ref)).reason == "STALE_TARGET"
        assert (
            await body.operate("MOVE", "other", Ref(ref.self_id, "old", "run", "request"))
        ).reason == "STALE"
        assert not child.sent and not child.probes and not rows(body.journal.path)
        await body.close()
        body.journal.reserve(ref, "native", "forward")
        other = LiveBody(
            CONFIG, journal=body.journal, operations=frozenset({"MOVE"}), route=body.route
        )
        with pytest.raises(MoveHold, match="unresolved"):
            await other.connect(ref.self_id, "new")
        assert other.channel is None

    asyncio.run(case())


def test_cancellation_after_dispatch_stops_once_and_holds_reissue(tmp_path, monkeypatch):
    root = tmp_path / "self"
    child, body = make_body(root, monkeypatch)

    async def case():
        stop, worker, session = await started(root, MockBackend(), body)
        await until(lambda: child.sent)
        (run_id,) = session.execution.runs
        assert session.execution.cancel(run_id)
        await until(lambda: events(session, "RUN_ENDED"))
        assert [s[0] for s in child.sent] == ["start", "stop"]
        assert not body.journal.ready()
        assert events(session, "RUN_ENDED")[0]["outcome"] == "UNKNOWN"
        stop.set()
        await asyncio.wait_for(worker, 2)
        assert not body.restart_safe

    asyncio.run(case())


@pytest.mark.parametrize("remaining, duration", [(2, 200), (1, 150), (0.7, 100)])
def test_approach_releases_earlier_without_extending_watchdog(remaining, duration):
    fix = RouteFix("native", 1, "shelter", "forward", remaining, 1, False)
    assert fix.release_ms == duration


@pytest.mark.parametrize("change", ["destination", "goal", "farther"])
def test_initial_probe_owns_route_admission_and_progress_baseline(tmp_path, monkeypatch, change):
    def project(row):
        before = row.kind == "probe" and row.request_id.endswith(":before")
        destination = "new" if change == "destination" and before else "origin"
        ticks = 100 if change == "goal" and before else 900
        distance = 5 if row.kind == "spawn" else (3 if before else 3.2)
        return shelter_sample(row, site=destination, remaining=distance, ticks=ticks)

    root = tmp_path / "self"
    child, body = make_body(root, monkeypatch, route=project)

    async def case():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            event = events(session, "RUN_ENDED")[0]
            if change == "farther":
                assert event["reason"] == "NO_OBSERVED_PROGRESS" and event["outcome"] == "FAILED"
                assert len(child.sent) == 2
            else:
                assert event["reason"] == "STALE_TARGET" and event["outcome"] is None
                assert not child.sent and not rows(body.journal.path)
            assert not body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_rejected_post_stop_probe_cannot_clear_move_reservation(tmp_path, monkeypatch):
    root = tmp_path / "self"
    child, body = make_body(root, monkeypatch)
    receive = child.receive

    async def duplicate_slots():
        row = await receive()
        if ":after:" in (getattr(row, "request_id", None) or ""):
            return replace(
                row, snapshot=replace(row.snapshot, inventory=row.snapshot.inventory * 2)
            )
        return row

    child.receive = duplicate_slots

    async def case():
        _, worker, _ = await started(root, MockBackend(), body)
        with pytest.RaisesGroup(MoveHold, flatten_subgroups=True):
            await asyncio.wait_for(worker, 2)
        assert [s[0] for s in child.sent] == ["start", "stop"]
        assert not body.journal.ready()
        assert rows(body.journal.path)[0][1] == "PREPARED_UNRESOLVED"
        assert not body.restart_safe
        assert child.process_returncode == -15
        assert await child.terminate() == -15

    asyncio.run(case())


@pytest.mark.parametrize(
    "native,reason,at,expected",
    [
        ("old", "OBSERVED_ARRIVAL", 1, "UNKNOWN"),
        ("native", "OBSERVED_ARRIVAL", 0, "UNKNOWN"),
        ("native", "OBSERVED_ARRIVAL", None, "UNKNOWN"),
        ("native", "OBSERVED_PROGRESS", 0, "SUCCESS"),
        ("native", "OBSERVED_ARRIVAL", 1, "SUCCESS"),
        ("native", "INVALID", 1, "UNKNOWN"),
    ],
)
def test_native_receipt_cannot_override_attachment_or_arrival_observation(
    native, reason, at, expected
):
    from relay_v02.decision import Skill
    from relay_v02.execution import Action
    from relay_v02.perception import Frame, Perception, State
    from relay_v02.plugins import ObservedReceipt

    p = Perception("self", "runtime")
    p.receive(Frame("self", "runtime", 1, 1, (State("AtShelter", 0),)))
    ref = Ref("self", "runtime", "run", "request")

    async def send(operation, target, sent):
        p.receive(Frame("self", "runtime", 5, 5, (State("AtShelter", at),)))
        return ObservedReceipt(sent, 5, reason, operation, target, native, 2, 3, 4, "SUCCESS")

    action = Action(
        SimpleNamespace(operate=send, native_session="native"), SimpleNamespace(perception=p)
    )
    result = asyncio.run(action.run(Skill("MOVE", "MOVE", "ReturnMargin", "shelter"), ref))
    assert result.outcome == expected
