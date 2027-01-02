"""A terminal native writer can release authority without proving its effect."""

import asyncio
import json
import sqlite3
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerEffectRelease,
    MineflayerEffectResult,
    MineflayerObservation,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_creation import CreateChild


@pytest.mark.parametrize("change", [
    {"authority_released": False}, {"authority_released": 1},
    {"authority_released": None}, {"dispatch": "NOT_APPLIED"},
    {"effect": "clear_controls"},
])
def test_wire_rejects_invalid_release(change):
    row = dict(type="effect_result", session_id="native", seq=5, action_id="r",
               effect="place_oak_plank", result="rejected", error="unknown",
               authority_released=True)
    assert parse_mineflayer_line(json.dumps(row), creation="both").authority_released is True
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(row | change), creation="both")


@pytest.mark.parametrize("result,proof,ready,retired", [
    ("rejected", None, True, False),
    ("rejected", True, True, True),
    ("rejected", True, False, False),
    ("applied", True, True, True),
    ("applied", None, True, False),
])
def test_actual_runtime_place_release_is_not_outcome(tmp_path, monkeypatch, result, proof, ready, retired):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "test", []))

        class Child(CreateChild):
            async def send_creation(self, key, *, witness, effect_name):
                if effect_name != "place_oak_plank":
                    return await super().send_creation(key, witness=witness, effect_name=effect_name)
                self.sent.append(effect_name)
                self.seq += 1
                self.inbox.put_nowait(MineflayerEffectResult(
                    "native", self.seq, key, effect_name, result,
                    "partial" if result == "rejected" else None, None, proof,
                ))
                # No observed place outcome, but the physical candidate disappears.
                self.site = None

            async def receive(self):
                msg = await super().receive()
                if (isinstance(msg, MineflayerObservation) and msg.request_id
                        and msg.request_id.endswith(":authority_release") and not ready):
                    return replace(msg, snapshot=replace(msg.snapshot, hand_ready=False))
                return msg

        child = Child(journal)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT", "PLACE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            end = events(session, "RUN_ENDED")[-1]
            assert end["reason"] == ("EFFECT_AUTHORITY_RELEASED" if retired else "HOLD")
            assert end["outcome"] == "UNKNOWN"
            assert child.sent == ["craft_oak_planks", "place_oak_plank"]
            assert journal.ready() is retired and body._hold is not retired
            assert body.confirmed_available("CRAFT", *body._identity) is retired
            with sqlite3.connect(journal.path) as db:
                if retired:
                    row = db.execute("SELECT outcome,reason,proof_json FROM retired_operations").fetchone()
                    assert row[:2] == ("UNKNOWN", "EFFECT_AUTHORITY_RELEASED")
                    assert json.loads(row[2])["ack"]["authority_released"] is True
                    assert db.execute("SELECT COUNT(*) FROM effects").fetchone() == (1,)
                else:
                    assert db.execute("SELECT COUNT(*) FROM effects WHERE state='PREPARED_UNRESOLVED'").fetchone() == (1,)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize("mode,accepted", [
    ("rejection",True), ("timeout",True), ("applied",True),
    ("missing",False), ("hand-unknown",True),
])
def test_actual_runtime_independent_release_after_uncertain_place(tmp_path, monkeypatch, mode, accepted):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "test", []))

        class Child(CreateChild):
            async def send_creation(self, key, *, witness, effect_name):
                if effect_name != "place_oak_plank":
                    return await super().send_creation(key, witness=witness, effect_name=effect_name)
                self.sent.append(effect_name)
                self.site = None
                if mode == "timeout":
                    raise TimeoutError("uncertain send")
                self.seq += 1
                result = "applied" if mode == "applied" else "rejected"
                self.inbox.put_nowait(MineflayerEffectResult(
                    "native", self.seq, key, effect_name, result,
                    "still air" if result == "rejected" else None,
                ))

            async def receive(self):
                msg = await super().receive()
                if (isinstance(msg,MineflayerObservation) and msg.request_id
                        and msg.request_id.endswith(":effect_release:place_oak_plank")):
                    if mode == "missing":
                        return msg
                    key = msg.request_id.replace(":effect_release:", ":")
                    actor = msg.snapshot.actor
                    return replace(msg,snapshot=replace(msg.snapshot,
                        effect_release=MineflayerEffectRelease(key,actor),
                        hand_ready=mode != "hand-unknown"))
                return msg

        child = Child(journal)
        async def launch(*args, **kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
        body = LiveBody(child.started.config,journal=journal,operations=frozenset({"CRAFT","PLACE"}))
        stop,worker,session = await started(root,MockBackend(),body)
        try:
            await until(lambda:len(events(session,"RUN_ENDED"))>=2)
            end=events(session,"RUN_ENDED")[-1]
            assert end["reason"] == ("EFFECT_AUTHORITY_RELEASED" if accepted else "HOLD")
            assert end["outcome"] == "UNKNOWN"
            assert child.sent == ["craft_oak_planks","place_oak_plank"]
            assert journal.ready() is accepted and body._hold is not accepted
            assert body.confirmed_available("CRAFT", *body._identity) is accepted
            with sqlite3.connect(journal.path) as db:
                if accepted:
                    row=db.execute("SELECT outcome,reason,proof_json FROM retired_operations").fetchone()
                    assert row[:2]==("UNKNOWN","EFFECT_AUTHORITY_RELEASED")
                    assert json.loads(row[2])["effect_release"]["action_id"].endswith(":place_oak_plank")
                else:
                    assert db.execute("SELECT COUNT(*) FROM effects WHERE state='PREPARED_UNRESOLVED'").fetchone()==(1,)
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


@pytest.mark.parametrize("change,snapshot_change", [
    ({"request_id":"different:effect_release:place_oak_plank"},{}),
    ({"kind":"move"},{}),
    ({},{"actor":{"entity_id":11,"spawn_seq":2}}),
    ({},{"effect_release":{"action_id":"run:place_oak_plank","actor":{"entity_id":10,"spawn_seq":2},"extra":True}}),
    ({},{"effect_release":{"action_id":"run:clear_controls","actor":{"entity_id":10,"spawn_seq":2}}}),
])
def test_fresh_release_wire_requires_linked_same_actor_probe(change,snapshot_change):
    from test_v02_destination_move_wire import parse, wire
    row=wire(key="run:effect_release:place_oak_plank")
    row["snapshot"]["effect_release"]={"action_id":"run:place_oak_plank","actor":row["snapshot"]["actor"]}
    assert parse(row).snapshot.effect_release.action_id=="run:place_oak_plank"
    row.update(change)
    row["snapshot"].update(snapshot_change)
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)


@pytest.mark.parametrize("fault", ("cancel-dispatch", "cancel-read", "timeout-read"))
@pytest.mark.parametrize("proof", (True, False))
def test_uncertain_effect_cancel_or_result_read_uses_only_exact_release(tmp_path, monkeypatch, fault, proof):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "test", []))

        class Child(CreateChild):
            def __init__(self, j):
                super().__init__(j)
                self.place_attempted = asyncio.Event()
                self.read_waiting = asyncio.Event()

            async def send_creation(self, key, *, witness, effect_name):
                if effect_name != "place_oak_plank":
                    return await super().send_creation(key, witness=witness, effect_name=effect_name)
                self.sent.append(effect_name)
                self.site = None  # Neither a successful effect nor new work is inferred.
                self.place_attempted.set()
                if fault == "cancel-dispatch":
                    await asyncio.Future()  # The send's caller loses its outcome; no replay.
                self.ack(key, effect_name)

            async def send_observe(self, key):
                if self.place_attempted.is_set() and key.endswith(":after:0"):
                    self.probes.append(key)
                    self.read_waiting.set()
                    if fault == "timeout-read":
                        raise TimeoutError("synthetic unavailable effect read")
                    if fault == "cancel-read":
                        await asyncio.Future()
                return await super().send_observe(key)

            async def receive(self):
                msg = await super().receive()
                if (proof and isinstance(msg, MineflayerObservation) and msg.request_id
                        and msg.request_id.endswith(":effect_release:place_oak_plank")):
                    return replace(msg, snapshot=replace(msg.snapshot, effect_release=MineflayerEffectRelease(
                        msg.request_id.replace(":effect_release:", ":"), msg.snapshot.actor)))
                return msg

        child = Child(journal)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT", "PLACE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await asyncio.wait_for(child.place_attempted.wait(), 2)
            if fault != "timeout-read":
                if fault == "cancel-read":
                    await asyncio.wait_for(child.read_waiting.wait(), 2)
                run, = tuple(session.execution.runs)
                assert session.execution.cancel(run)
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            end = events(session, "RUN_ENDED")[-1]
            assert end["outcome"] == "UNKNOWN"
            assert end["reason"] == ("EFFECT_AUTHORITY_RELEASED" if proof else
                "HOLD" if fault == "timeout-read" else "CANCELLED_AFTER_DISPATCH")
            assert child.sent == ["craft_oak_planks", "place_oak_plank"]
            assert len([p for p in child.probes if p.endswith(":effect_release:place_oak_plank")]) == 1
            assert journal.ready() is proof and body._hold is not proof
            with sqlite3.connect(journal.path) as db:
                if proof:
                    retired = db.execute("SELECT outcome,reason,proof_json FROM retired_operations").fetchone()
                    assert retired[:2] == ("UNKNOWN", "EFFECT_AUTHORITY_RELEASED")
                    assert json.loads(retired[2])["effect_release"]["action_id"].endswith(":place_oak_plank")
                else:
                    assert db.execute("SELECT COUNT(*) FROM effects WHERE state='PREPARED_UNRESOLVED'").fetchone() == (1,)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())

def test_passive_release_wire_requires_same_live_body_and_no_probe_request():
    from test_v02_destination_move_wire import parse, wire
    row=wire(key="run:effect_release:place_oak_plank")
    row["snapshot"]["effect_release"]={"action_id":"run:place_oak_plank","actor":row["snapshot"]["actor"]}
    row.pop("request_id")
    row["kind"]="inventory"
    assert parse(row).snapshot.effect_release.action_id=="run:place_oak_plank"
    for kind in ("spawn","respawn","death","probe"):
        with pytest.raises(MineflayerAdapterProtocolError):
            parse(dict(row,kind=kind))
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(dict(row,request_id="wrong:effect_release:place_oak_plank"))
