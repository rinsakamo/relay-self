"""Narrow RELEASE via the ordinary Runtime and its real SQLite owner."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer import v02_effects
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerEntityFact,
    MineflayerInventoryItem,
    MineflayerObservation,
    encode_drop,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_release import DropReadback, DropView
from relay_v02.observations import ObservedDrop, ObservedObjects
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_mineflayer_process_session import observation_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild

LEVEL = "minecraft:overworld"
SLOT = 11
TARGET = f"dirt:{SLOT}"
FULL = tuple(
    MineflayerInventoryItem("dirt", 1, i) if i == SLOT
    else MineflayerInventoryItem("cobblestone", 64, i)
    for i in range(9, 45)
)


class DropChild(ScriptedChild):
    def __init__(self, journal, mode):
        super().__init__(journal)
        self.started.config = replace(CONFIG, release=True)
        self.mode = mode
        self.attempted = False
        self.birth = self.before = None
        self.drop_starts = asyncio.Event()

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        proof, items, nearby, observed = None, FULL, (), None
        slot = SLOT
        if self.mode == "room":
            items = items[:-1]
        if self.attempted:
            slot = None
            if self.mode != "inventory-unchanged":
                items = tuple(i for i in FULL if i.slot != SLOT)
            if self.mode not in ("missing-drop", "withhold-ack"):
                s = row.snapshot.position
                nearby = (
                    MineflayerEntityFact(17, "item", "other", 1, replace(s, x=s.x + 1)),
                )
                kind = "oak_log" if self.mode == "wrong-item" else "dirt"
                observed = ObservedObjects(LEVEL, 1, (), (ObservedDrop(17, self.birth, kind),))
                if ":after:" in (row.request_id or ""):
                    proof = DropReadback(self.before, SLOT, 17, self.birth)
        return replace(row, snapshot=replace(
            row.snapshot, inventory=items, nearby_entities=nearby, observed_objects=observed,
            nearby_entities_coverage=replace(
                row.snapshot.nearby_entities_coverage, candidate_count=len(nearby),
            ),
            release=DropView(LEVEL, 1, slot, proof),
        ))

    async def send_drop(self, key, *, witness, cancel=False):
        assert witness == self.probes[-1] and key.removesuffix(":drop_dirt") == witness[:-7]
        assert records(self.journal)[0][:3] == ("DROP", TARGET, "PREPARED_UNRESOLVED")
        self.sent.append("cancel_drop" if cancel else "drop_dirt")
        if not cancel:
            self.attempted = True
            self.before = witness
            self.birth = self.seq + 1
            self.drop_starts.set()
            if self.mode != "withhold-ack":
                self.ack(key, "drop_dirt")


@pytest.mark.parametrize("mode", ("valid", "inventory-unchanged", "missing-drop", "wrong-item", "room"))
def test_release_drops_once_only_under_pressure_and_needs_both_native_witnesses(tmp_path, monkeypatch, mode):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
    child = DropChild(journal, mode)

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    body = LiveBody(child.started.config, journal=journal, operations=frozenset({"DROP"}))

    async def run():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            if mode == "room":
                child.emit("inventory")
                await session.perception.wait_through(child.seq)
                assert not child.sent and not records(journal)
                assert not tuple(session.execution.capability.candidates())
                return
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (result,) = events(session, "RUN_ENDED")
            assert result["skill_id"] == "DROP" and result["target"] == TARGET
            assert child.sent == ["drop_dirt"] and len(child.readers) == 1
            if mode == "valid":
                assert result["reason"] == "OBSERVED_DROP"
                assert journal.ready()
                assert json.loads(records(journal)[0][-1])["facts"]["drop"] == 17
            else:
                assert result["reason"] == "HOLD" and result["outcome"] == "UNKNOWN"
                assert not journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_cancel_of_pending_drop_cannot_retry_or_settle(tmp_path, monkeypatch):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
    child = DropChild(journal, "withhold-ack")

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    body = LiveBody(child.started.config, journal=journal, operations=frozenset({"DROP"}))

    async def run():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await asyncio.wait_for(child.drop_starts.wait(), 2)
            run, = tuple(session.execution.runs)
            assert session.execution.cancel(run)
            await until(lambda: "cancel_drop" in child.sent)
            assert child.sent == ["drop_dirt", "cancel_drop"]
            await until(lambda: bool(events(session, "RUN_ENDED")))
            # The cancellation may query the ended old writer once, but
            # absent its independent proof it may neither retry nor settle.
            assert len(child.probes) == 2 and child.probes[-1].endswith(":effect_release:drop_dirt")
            assert not journal.ready() and body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


@pytest.mark.parametrize("delta, kind, writes", [(0.01, "move", True), (4, "forcedMove", False)])
def test_release_binds_the_site_before_a_durable_reservation(
    tmp_path, monkeypatch, delta, kind, writes
):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
    child = DropChild(journal, "valid")
    body = LiveBody(child.started.config, journal=journal, operations=frozenset({"DROP"}))
    original_io = v02_effects.joined_io

    async def launch(*_args, **_kwargs):
        return child

    async def moved_during_owner_io(call, *args):
        result = await original_io(call, *args)
        if call == journal.prepare_effect:
            assert records(journal)[0][:3] == ("DROP", TARGET, "PREPARED_UNRESOLVED")
            child.x += delta
            child.emit(kind)
            await until(lambda: body.channel.latest.snapshot.position.x == child.x)
        return result

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_effects, "joined_io", moved_during_owner_io)

    async def run():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (result,) = events(session, "RUN_ENDED")
            if writes:
                assert result["reason"] == "OBSERVED_DROP"
                assert child.sent == ["drop_dirt"] and journal.ready()
            else:
                assert result["reason"] == "STALE_TARGET" and result["outcome"] is None
                assert child.sent == [] and len(child.probes) == 1 and journal.ready()
                assert not records(journal) and not body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_exact_release_stream_negotiation_refuses_legacy_or_unbound_results():
    frame = json.loads(observation_line())
    frame["snapshot"].update(
        actor={"entity_id": 10, "spawn_seq": 1},
        release={"level": LEVEL, "epoch": 1, "slot": SLOT, "readback": None},
    )
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(frame))
    assert parse_mineflayer_line(json.dumps(frame), release=True).snapshot.release.slot == SLOT
    assert json.loads(encode_drop("a:drop_dirt", witness="a:before"))["effect"] == "drop_dirt"
    with pytest.raises(MineflayerAdapterProtocolError):
        encode_drop("a:drop_dirt", witness="b:before")


def test_generic_drop_actual_runtime_chooses_stack_with_exact_quantity(tmp_path, monkeypatch):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
    target = "cobblestone:9:64"

    class GenericChild(DropChild):
        async def receive(self):
            row = await super().receive()
            if not isinstance(row, MineflayerObservation):
                return row
            snap = row.snapshot
            if not self.attempted:
                release = DropView(LEVEL, 1, SLOT, None, (target, "dirt:11:1"))
                items = FULL
            else:
                proof = None if snap.release.readback is None else DropReadback(
                    self.before, 9, 17, self.birth, "cobblestone", 64)
                release = DropView(LEVEL, 1, None, proof, ())
                items = tuple(i for i in FULL if i.slot != 9)
            objects = snap.observed_objects
            if objects is not None:
                objects = replace(objects, drops=(ObservedDrop(17, self.birth, "cobblestone"),))
            return replace(row, snapshot=replace(snap, release=release, inventory=items, observed_objects=objects))

        async def send_drop(self, key, *, witness, target=None, cancel=False):
            assert not cancel and target == "cobblestone:9:64"
            assert records(self.journal)[0][:3] == ("DROP", target, "PREPARED_UNRESOLVED")
            self.attempted = True
            self.before = witness
            self.birth = self.seq + 1
            self.sent.append("drop_dirt")
            self.ack(key, "drop_dirt")

    class ChooseStack(MockBackend):
        async def select(self, prompt, identifiers):
            options = json.loads(prompt)["options"]
            choices = {k: v["skill"]["target"] for k, v in options.items() if isinstance(v, dict)}
            assert set(choices.values()) == {target, "dirt:11:1"}
            return next(k for k, v in choices.items() if v == target)

    child = GenericChild(journal, "valid")
    async def launch(*_args, **_kwargs):
        return child
    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    body = LiveBody(child.started.config, journal=journal, operations=frozenset({"DROP"}))

    async def run():
        stop, worker, session = await started(root, ChooseStack(), body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            result, = events(session, "RUN_ENDED")
            assert result["reason"] == "OBSERVED_DROP" and result["target"] == target
            assert journal.ready() and child.sent == ["drop_dirt"]
            assert json.loads(records(journal)[0][-1])["facts"]["count"] == [64, 0]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(run())
