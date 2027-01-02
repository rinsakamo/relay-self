"""Actual Runtime, Action and SQLite; only physical Native/LLM are fixtures."""

import asyncio
import json
import sqlite3
from itertools import count

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import incoming
from test_v02_b2_live_move import ScriptedChild
from test_v02_b2_move import rows
from test_v02_c_walk_native import WalkOnce, offer
from test_v02_observed_steps import CONFIGURED


class ChooseTwice(WalkOnce):
    async def select(self, prompt, identifiers):
        self.decisions.append(json.loads(prompt))
        return identifiers[0] if len(self.decisions) <= 2 else identifiers[-1]


class RetiringChild(ScriptedChild):
    """One body and a control-off assertion independently observed after STOP."""

    def __init__(self, journal, mode):
        self.mode_now = mode
        self.site = None
        self.x, self.z = 0.24, 0.64
        self.starts = self.stops = 0
        self.fence = None
        self.next_reads = []
        self.admitted_spawn = 1
        super().__init__(journal)
        self.started.config = CONFIGURED
        self.new_grant()

    def new_grant(self):
        self.site = offer(self.seq + 1)
        self.emit("move")

    def emit(self, kind, request_id=None):
        self.seq += 1
        if kind == "spawn":
            self.admitted_spawn = self.seq
        row = incoming(self.seq, site=self.site, kind=kind, z=self.z)
        body = row["snapshot"]
        body["actor"]["spawn_seq"] = self.admitted_spawn
        body["position"]["x"] = self.x
        body["time"]["time_of_day"] = self.tick + 100
        body["health"] = self.health if kind != "death" else 0
        if request_id:
            row["request_id"] = request_id
        if request_id and ":after:" in request_id and self.mode_now == "released":
            body["control_release"] = dict(
                action_id=request_id.rsplit(":after:", 1)[0] + ":stop", actor=body["actor"]
            )
        if kind == "spawn" and self.fence:
            body["retired_body"] = self.fence
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), move=CONFIGURED.move))

    def respawn(self, *, proven):
        self.site = None
        old = self.admitted_spawn
        self.emit("death")
        self.fence = dict(entity_id=10, spawn_seq=old, death_seq=self.seq) if proven else None
        self.emit("respawn")
        self.x, self.z = 0.24, 0.64
        self.emit("spawn")
        self.fence = None
        self.mode_now = "normal"
        self.new_grant()

    async def send_set_control(self, key, **fields):
        assert rows(self.journal.path)[-1][1] == "PREPARED_UNRESOLVED"
        assert fields["step_seq"] == self.site["source_seq"]
        self.source = self.site["source_seq"]
        self.site = {**self.site, "issued": True}
        self.starts += 1
        self.sent.append(("start", key))
        self.ack(key, "set_control")

    async def send_clear_controls(self, key, *, witness):
        assert witness == key[:-5] + ":before"
        self.stops += 1
        self.sent.append(("stop", key))
        if self.mode_now != "lost-stop":
            self.ack(key, "clear_controls")

    async def send_observe(self, key, *, settled_step=None):
        self.probes.append(key)
        if settled_step is not None:
            assert self.journal.ready() and settled_step == self.source
            self.next_reads.append(key)
            self.site = None
            self.emit("probe", key)
            self.mode_now = "normal"
            self.new_grant()
            return
        if ":after:" in key:
            index = int(key.rsplit(":", 1)[1])
            self.tick += 20
            if index == 0:
                self.x += 0.45
                self.z += 0.45
            if self.mode_now in {"released", "unproven"} and index == 2:
                self.z += 0.218332
                self.site = None
        self.emit("probe", key)


def archived(journal):
    with sqlite3.connect(journal.path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='retired_operations'").fetchone():
            return []
        return db.execute(
            "SELECT request_id,outcome,reason,proof_json FROM retired_operations"
        ).fetchall()


@pytest.mark.parametrize(
    "mode,death,proof,expected",
    [
        ("released", False, False, "CONTROL_RELEASED"),
        ("unproven", False, False, None),
        ("unproven", True, False, None),
        ("unproven", True, True, "BODY_RETIRED"),
        ("lost-stop", True, True, "BODY_RETIRED"),
    ],
)
def test_real_runtime_retires_only_independently_released_old_authority(
    tmp_path, monkeypatch, mode, death, proof, expected
):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore", []))

    async def scenario():
        child = RetiringChild(journal, mode)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        world = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
        backend = ChooseTwice()
        normal_rpc = v02_move._RPC_S
        if mode == "lost-stop":
            monkeypatch.setattr(v02_move, "_RPC_S", 0.2)
        stop, worker, session = await started(root, backend, world, explore_regions=False)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 1)
            first = events(session, "RUN_ENDED")[0]
            assert (first["outcome"], first["reason"]) == (
                "UNKNOWN",
                "MOVE_POSE_UNCONFIRMED" if mode == "released" else "HOLD",
            )
            if mode != "released":
                for _ in range(8):
                    child.emit("move")
                await session.perception.wait_through(child.seq)
                assert child.starts == child.stops == 1 and world._hold and not journal.ready()
                if mode == "lost-stop":
                    # Only the intentional lost first STOP has the artificial
                    # short deadline. The new body uses the ordinary RPC
                    # budget, including under a loaded CPU test suite.
                    monkeypatch.setattr(v02_move, "_RPC_S", normal_rpc)
            if death:
                child.respawn(proven=proof)
                await session.perception.wait_through(child.seq)
                assert session.perception.body_available
            if expected:
                await until(lambda: child.starts >= 2)
                await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
                assert child.starts == child.stops == 2 and not world._hold and journal.ready()
                (old,) = archived(journal)
                assert old[1:3] == ("UNKNOWN", expected)
                assert (
                    len(rows(journal.path)) == 1
                    and rows(journal.path)[0][1] == "NATIVE_MOVE_SETTLED"
                )
                second = events(session, "RUN_ENDED")[1]
                assert second["outcome"] == "SUCCESS"
                if death:
                    assert session.perception.body_epoch == 1
            else:
                for _ in range(16):
                    child.emit("move")
                await session.perception.wait_through(child.seq)
                assert (
                    child.starts == 1
                    and not journal.ready()
                    and archived(journal) == []
                    and world._hold
                )
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert child.process_returncode == 0
        state = restore(root)
        assert state.self_id == journal.self_id
        from tools.v02_stage_c import _world_ledger_census

        census = _world_ledger_census(state)
        assert census["unresolved"] == (0 if expected else 1)
        assert census["retired_unknown"] == (
            [dict(table="moves", outcome="UNKNOWN", reason=expected, count=1)] if expected else []
        )

    asyncio.run(scenario())


def test_repeated_normal_respawn_rebuilds_body_without_duplicate_old_move(tmp_path, monkeypatch):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore", []))

    async def scenario():
        child = RetiringChild(journal, "normal")

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, body, explore_regions=False)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            await until(lambda: len(backend.decisions) >= 2)
            for epoch in range(1, 9):
                before = len(backend.decisions)
                child.respawn(proven=True)
                await session.perception.wait_through(child.seq)
                await until(lambda: len(backend.decisions) > before)
                assert (
                    session.perception.body_epoch == epoch
                    and session.perception.body_frame.walk is not None
                )
                assert not body._hold and journal.ready()
            assert child.starts == child.stops == 1 and archived(journal) == []
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_destination_stop_release_never_upgrades_to_arrival_after_external_drift(
    tmp_path, monkeypatch
):
    from dataclasses import replace

    from adapters.mineflayer.python_protocol import MineflayerControlRelease, MineflayerObservation
    from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK, DestinationChild

    class ReleasedDestination(DestinationChild):
        async def receive(self):
            item = await super().receive()
            if (
                isinstance(item, MineflayerObservation)
                and item.kind == "probe"
                and ":after:" in item.request_id
            ):
                receipt = MineflayerControlRelease(
                    item.request_id.rsplit(":after:", 1)[0] + ":stop", item.snapshot.actor
                )
                item = replace(item, snapshot=replace(item.snapshot, control_release=receipt))
            return item

        async def send_observe(self, key, *, settled_step=None, destination=None):
            if settled_step is not None:
                assert self.journal.ready() and archived(self.journal)[0][1:3] == (
                    "UNKNOWN",
                    "CONTROL_RELEASED",
                )
                self.probes.append(key)
                self.next_reads.append((key, settled_step, destination))
                self.site = None
                # Even when a late site appears near the destination, the
                # previous MOVE cannot claim spatial settlement/arrival.
                self.terminal_status = dict(target=self.target, status="UNKNOWN")
                self.emit("probe", key)
                self.site = offer(self.seq + 1)
                self.emit("move")
                return
            if key.endswith(":after:2"):
                self.z += 0.218332
            await super().send_observe(key, settled_step=settled_step, destination=destination)

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore", []))
        child = ReleasedDestination(journal, "arrival")

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            (result,) = events(session, "RUN_ENDED")
            assert (result["outcome"], result["reason"]) == ("UNKNOWN", "DESTINATION_UNCONFIRMED")
            assert child.sent == ["start", "stop"] and len(child.next_reads) == 1
            assert journal.ready() and not body._hold and rows(journal.path) == []
            assert archived(journal)[0][1:3] == ("UNKNOWN", "CONTROL_RELEASED")
            await until(lambda: len(backend.decisions) >= 2)
            assert session.perception.body_frame.walk is not None
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize("proven", [True, False])
def test_observed_new_body_recovers_only_its_held_effect_not_old_food_result(
    tmp_path, monkeypatch, proven
):
    from dataclasses import replace

    from adapters.mineflayer.python_protocol import MineflayerObservation, MineflayerRetiredBody
    from relay_v02.plugins import MockBackend
    from test_v02_b2_live_effects import GameChild, records
    from test_v02_b2_live_move import CONFIG

    class RetiredEffectChild(GameChild):
        def __init__(self, journal):
            self.fence = None
            super().__init__(journal, "eat-no-change")

        async def receive(self):
            item = await super().receive()
            if isinstance(item, MineflayerObservation) and item.kind == "spawn" and self.fence:
                item = replace(item, snapshot=replace(item.snapshot, retired_body=self.fence))
            return item

        async def send_consume_held(self, key, *, witness):
            self.sent.append("consume")
            self.ack(key, "consume_held")
            if self.mode == "eat":
                self.bread, self.food = 0, 15

        def respawn(self):
            old = self.spawn_seq
            self.health = 0
            self.emit("death")
            self.fence = MineflayerRetiredBody(10, old, self.seq) if proven else None
            self.emit("respawn")
            self.health = 20
            self.mode = "eat"
            self.emit("spawn")

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Eat", []))
        child = RetiredEffectChild(journal)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(CONFIG, journal=journal, operations=frozenset({"EAT"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            assert events(session, "RUN_ENDED")[0]["outcome"] == "UNKNOWN" and body._hold
            assert child.sent == ["equip", "consume"] and not journal.ready()
            child.respawn()
            await session.perception.wait_through(child.seq)
            if proven:
                await until(lambda: len(child.sent) == 4)
                await until(
                    lambda: any(r["outcome"] == "SUCCESS" for r in events(session, "RUN_ENDED"))
                )
                assert not body._hold and journal.ready() and child.bread == 0 and child.food == 15
                assert records(journal)[0][2] == "OBSERVED" and archived(journal)[0][1:3] == (
                    "UNKNOWN",
                    "BODY_RETIRED",
                )
            else:
                for _ in range(10):
                    child.emit("health")
                await session.perception.wait_through(child.seq)
                assert child.sent == ["equip", "consume"] and body._hold and not journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_frontier_external_displacement_is_raw_not_credited_progress(tmp_path, monkeypatch):
    from dataclasses import replace

    from adapters.mineflayer.python_protocol import MineflayerControlRelease, MineflayerObservation
    from relay_v02.decision import Skill
    from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK
    from test_v02_frontier_move_wire import TARGET, RoutedFrontierChild, WaitBackend

    class ReleasedFrontier(RoutedFrontierChild):
        async def receive(self):
            item = await super().receive()
            if (
                isinstance(item, MineflayerObservation)
                and item.kind == "probe"
                and ":after:" in item.request_id
            ):
                proof = MineflayerControlRelease(
                    item.request_id.rsplit(":after:", 1)[0] + ":stop", item.snapshot.actor
                )
                item = replace(item, snapshot=replace(item.snapshot, control_release=proof))
            return item

        async def send_observe(self, key, *, settled_step=None, destination=None):
            if settled_step is not None:
                assert self.journal.ready() and archived(self.journal)[0][1:3] == (
                    "UNKNOWN",
                    "CONTROL_RELEASED",
                )
                self.site = None
                self.terminal_status = dict(target=TARGET, status="UNKNOWN")
                self.emit("probe", key)
                return
            if key.endswith(":after:2"):
                self.z += 0.218332
            await super().send_observe(key, settled_step=settled_step, destination=destination)

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore", []))
        child = ReleasedFrontier(journal, 15.5, 0.0, 0)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
        stop, worker, session = await started(root, WaitBackend(), body)
        try:
            action, ref = session.execution.action, session.execution._ref()
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET), ref)
            assert (result.outcome, result.reason) == ("UNKNOWN", "DESTINATION_UNCONFIRMED")
            assert result.evidence["pose_confirmed"] is False
            assert result.evidence["raw_forward_blocks"] == pytest.approx(15.718332)
            assert "progress_blocks" not in result.evidence and result.settled_frame is None
            assert journal.ready() and not body._hold and len(child.sent) == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
