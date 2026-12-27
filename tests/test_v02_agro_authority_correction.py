"""Forced pose change after an exact terminal agricultural ACK is not a writer."""
import asyncio
import json
import sqlite3

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEffectResult
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.agro import AGRO_OPERATIONS
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_c_agro import TARGET, CropChild


class CorrectedCrop(CropChild):
    def __init__(self, journal, proof):
        super().__init__(journal, "HARVEST", "ack-only")
        self.terminal_release = proof

    async def send_agro(self, key, *, witness, cancel=False):
        assert not cancel and witness == self.probes[-1]
        assert key == witness[:-7] + ":harvest_wheat"
        assert records(self.journal) == [("HARVEST", TARGET, "PREPARED_UNRESOLVED", None)]
        self.sent.append("harvest_wheat")
        self.witness = witness
        self.has_crop = False
        self.seq += 1
        self.inbox.put_nowait(MineflayerEffectResult(
            "native", self.seq, key, "harvest_wheat", "applied", None,
            authority_released=True if self.terminal_release else None,
        ))
        # A separate, later server pose correction is accepted by the owner.
        # No independent crop receipt is emitted, no success is synthesized.
        self.x = 0.25
        self.emit("forcedMove")


@pytest.mark.parametrize("released", [False, True])
def test_terminal_agro_then_corrected_pose_retires_only_with_certificate(tmp_path, monkeypatch, released):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "農作物を収穫する。", []))
        child = CorrectedCrop(journal, released)
        async def launch(*args, **kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=AGRO_OPERATIONS)
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            result, = events(session, "RUN_ENDED")
            assert result["outcome"] == "UNKNOWN"
            assert child.sent == ["harvest_wheat"]
            assert len(child.readers) == 1
            assert any(":after:" in key for key in child.probes)
            if released:
                assert result["reason"] == "EFFECT_AUTHORITY_RELEASED"
                assert not body._hold and journal.ready() and not records(journal)
                with sqlite3.connect(journal.path) as db:
                    reason, outcome, evidence = db.execute(
                        "SELECT reason,outcome,proof_json FROM retired_operations").fetchone()
                assert (reason,outcome)==("EFFECT_AUTHORITY_RELEASED","UNKNOWN")
                assert json.loads(evidence)["ack"]["authority_released"] is True
                assert any(key.endswith(":authority_release") for key in child.probes)
            else:
                assert result["reason"] == "HOLD"
                assert body._hold and not journal.ready()
                assert records(journal) == [("HARVEST", TARGET, "PREPARED_UNRESOLVED", None)]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
