"""End-to-end CPU Runtime -> Native reader -> BRACE command / independent WAL."""
import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerEffectRelease,
    MineflayerEffectResult,
    MineflayerObservation,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_attack_cues import wire
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_c_walk_native import CONFIGURED
from test_v02_reflex_evasion import HazardChild, PendingChoice


class ShieldHazardChild(HazardChild):
    def __init__(self, journal, mode):
        self.mode_brace = mode
        self.command = None
        self.issued = asyncio.Event()
        self.finish_brace = asyncio.Event()
        super().__init__(journal, "progress")

    async def receive(self):
        item = await super().receive()
        if not isinstance(item, MineflayerObservation):
            return item
        snapshot = item.snapshot
        updates = dict(defense_supported=True, defense_available=True,
                       defense_active=None if self.mode_brace.startswith("no-idle") else False)
        if item.request_id and item.request_id.endswith(":effect_release:brace_item"):
            if self.mode_brace != "missing-release":
                updates["effect_release"] = MineflayerEffectRelease(
                    self.command, snapshot.actor)
            if self.mode_brace in {"observed", "no-idle-observed"}:
                updates["defense_used"] = True
                updates["defense_active"] = False
        return replace(item, snapshot=replace(snapshot, **updates))

    async def send_brace(self, key, *, witness):
        assert key == witness[:-7] + ":brace_item"
        assert records(self.journal)[0][:3] == ("BRACE", "self", "PREPARED_UNRESOLVED")
        self.command = key
        self.sent.append(key)
        self.seq += 1
        self.inbox.put_nowait(MineflayerEffectResult(
            "native", self.seq, key, "brace_item", "applied", None))
        self.issued.set()

    async def send_observe(self, key, **kwargs):
        if key.endswith(":effect_release:brace_item"):
            await self.finish_brace.wait()
        await super().send_observe(key, **kwargs)

    def swing(self):
        self.seq += 1
        event = parse_mineflayer_line(wire(self.seq, toward_self=True))
        self.inbox.put_nowait(event)
        return event.seq


@pytest.mark.parametrize("mode,reason,outcome", [
    ("observed", "OBSERVED_DEFENSE", "SUCCESS"),
    ("released-unknown", "EFFECT_AUTHORITY_RELEASED", "UNKNOWN"),
    ("no-idle-unknown", "EFFECT_AUTHORITY_RELEASED", "UNKNOWN"),
    ("no-idle-observed", "OBSERVED_DEFENSE", "SUCCESS"),
    ("missing-release", "HOLD", "UNKNOWN"),
])
def test_native_brace_in_runtime_while_l1_pending(tmp_path, monkeypatch, mode, reason, outcome):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重。", []))
        child = ShieldHazardChild(journal, mode)
        body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
        async def launch(*_args, **_kw):
            return child
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        backend = PendingChoice(choose_move=False)
        stop, worker, session = await started(root, backend, body)
        try:
            await asyncio.wait_for(backend.selecting.wait(), 2)
            await until(lambda: session.perception.body_frame.defense_available is True)
            assert "BRACE" in body.operations
            assert not child.sent and journal.ready()
            # Native reader parses the original wire occurrence; L0 must work
            # while the ordinary L1 result remains pending.
            first = child.swing()
            await session.perception.wait_through(first)
            await asyncio.wait_for(child.issued.wait(), 2)
            assert len(child.sent) == 1
            overlapping = child.swing()
            await session.perception.wait_through(overlapping)
            assert len(child.sent) == 1
            assert not journal.ready()
            child.finish_brace.set()
            await until(lambda: any(r.get("pattern_id") == "BRACE"
                        for r in events(session, "RUN_ENDED")))
            ended = [r for r in events(session, "RUN_ENDED")
                     if r.get("pattern_id") == "BRACE"]
            assert len(ended) == 1
            assert (ended[0]["reason"], ended[0]["outcome"]) == (reason, outcome)
            assert ended[0]["stimulus_sequence"] == first
            assert len(child.sent) == 1 and len(child.readers) == 1
            if mode == "missing-release":
                assert body._hold and not journal.ready()
                assert records(journal)[0][2] == "PREPARED_UNRESOLVED"
            elif mode in {"observed", "no-idle-observed"}:
                assert journal.ready() and records(journal)
                assert ended[0]["native_evidence"]["after"] > ended[0]["native_evidence"]["ack"]
            else:
                assert not body._hold and journal.ready() and not records(journal)
            backend.answer.set()
        finally:
            backend.answer.set()
            child.finish_brace.set()
            child.finish.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
