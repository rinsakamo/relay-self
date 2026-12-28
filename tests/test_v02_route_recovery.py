"""No movement grant is not a confirmed dead end; ordinary Native evidence is."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerObservation,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create
from test_mineflayer_process_session import observation_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_directional_look import DirectionChild
from test_v02_route_construction import Backend


@pytest.mark.parametrize("qualification", ["NO_LANE", "ROUTE_UNKNOWN", None])
def test_native_idle_no_route_only_positive_evidence(tmp_path, monkeypatch, qualification):
    class Child(DirectionChild):
        reason = qualification

        async def receive(self):
            row = await super().receive()
            if isinstance(row, MineflayerObservation) and row.snapshot.look_focus is not None:
                return replace(row, snapshot=replace(row.snapshot, walk_qualification=self.reason))
            return row

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重に探索する。", []))
        child = Child(journal)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        backend = Backend("decline")
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            if qualification == "NO_LANE":
                await until(lambda: any(r["skill_id"] == "QUESTION" for r in events(session, "RUN_ENDED")))
                original = session.perception.body_frame.route_obstruction
                assert original is not None and original.reason == "NO_ROUTE"
                # Do not invent executable movement or editable block.
                assert not session.perception.body_frame.terrain_choices
                assert not session.perception.body_frame.walk
                assert len(backend.questions) == 1
                # Unknown observation does not become a new physical obstruction,
                # nor repeat a previously reviewed identical route on restoration.
                child.reason = "ROUTE_UNKNOWN"
                child.emit("move")
                await session.perception.wait_through(child.seq)
                assert session.perception.body_frame.route_obstruction is None
                child.reason = "NO_LANE"
                child.emit("move")
                await session.perception.wait_through(child.seq)
                for _ in range(4):
                    child.emit("move")
                await session.perception.wait_through(child.seq)
                await asyncio.sleep(0.025)
                assert session.perception.body_frame.route_obstruction == original
                assert len(backend.questions) == 1
            else:
                for _ in range(4):
                    child.emit("move")
                await session.perception.wait_through(child.seq)
                await asyncio.sleep(0.025)
                assert session.perception.body_frame.route_obstruction is None
                assert not backend.questions
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_walk_qualification_roundtrip_and_bad_values():
    row = json.loads(observation_line())
    row["snapshot"]["footing"] = None
    row["snapshot"]["walk_qualification"] = "NO_LANE"
    observation = parse_mineflayer_line(json.dumps(row), move="observed_steps")
    assert observation.snapshot.walk_qualification == "NO_LANE"
    for invalid in (True, "FAKE"):
        row["snapshot"]["walk_qualification"] = invalid
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(row), move="observed_steps")


def test_idle_observed_route_question_to_correlated_dig_and_new_obstruction(tmp_path, monkeypatch):
    from itertools import count

    from adapters.mineflayer import v02_live, v02_move
    from adapters.mineflayer.v02_gather import GatherObservation
    from relay_v02.observations import ObservedBlock, ObservedObjects
    from test_v02_b2_live_effects import records
    from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK
    from test_v02_frontier_move_wire import RoutedFrontierChild

    scope = ("minecraft:overworld", 1)
    cell = (1, 65, 0)

    class Child(RoutedFrontierChild):
        removed = False
        before = None

        async def receive(self):
            row = await super().receive()
            if not isinstance(row, MineflayerObservation):
                return row
            proof = (GatherObservation(self.before, *scope, cell, ())
                     if self.removed and ":after:" in (row.request_id or "") else None)
            block = ObservedBlock(*cell, "dirt") if not self.removed else ObservedBlock(0, 63, 0, "grass_block")
            return replace(row, snapshot=replace(
                row.snapshot, footing=None, walk_qualification="NO_LANE",
                hand_ready=True, observed_objects=ObservedObjects(
                    *scope, (block,), (), adjacent_walls=() if self.removed else (block,),
                ), gather=proof,
            ))

        async def send_observe(self, key, *, settled_step=None, destination=None):
            if key.endswith(":before"):
                self.before = key
            self.emit("probe", key)

        async def send_dig_block(self, key, *, witness, cell):
            assert witness == self.before and cell == (1, 65, 0)
            assert any(row[2] == "PREPARED_UNRESOLVED" for row in records(self.journal))
            self.sent.append("dig_block")
            self.removed = True
            self.ack(key, "dig_block")

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重に探索する。", []))
        child = Child(journal, 0., 0., 0, terminal="BLOCKED")
        child.started.config = replace(CONFIG_WITH_LOOK, gather="dig")

        async def launch(*a, **kw):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
        monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"MOVE", "LOOK", "DIG"}))
        backend = Backend("native")
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: any(e["skill_id"] == "DIG" for e in events(session, "RUN_ENDED")))
            ended = next(e for e in events(session, "RUN_ENDED") if e["skill_id"] == "DIG")
            assert ended["reason"] == "OBSERVED_BLOCK_REMOVAL" and journal.ready()
            assert child.sent == ["dig_block"]
            assert len(backend.questions) == 1
            child.emit("move")
            await session.perception.wait_through(child.seq)
            await until(lambda: len(backend.questions) == 2)
            assert journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
