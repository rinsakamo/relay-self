"""A terminal native writer can release authority without proving its effect."""

import asyncio
import json
import sqlite3
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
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
