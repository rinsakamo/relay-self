"""Ordinary CREATE selects the exact observed canopy cell, not a fabricated structure."""

import asyncio
from dataclasses import replace

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_c_creation import CreateChild


def test_observed_side_supported_canopy_uses_normal_select_and_wal(tmp_path, monkeypatch):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "木で作りたい", []))
        child = CreateChild(journal)
        # The separately tested Native provider proves the actual adjacent
        # upper wall geometry and top air volume; this fixture crosses the
        # ordinary Runtime's typed current placement interface.
        child.site = replace(child.site, x=0, y=66)

        async def launch(*_args, **_kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT", "PLACE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            child.emit("health")
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            craft, place = events(session, "RUN_ENDED")
            assert craft["reason"] == "OBSERVED_CRAFT"
            assert place["target"] == "minecraft:overworld@1:0:66:0"
            assert place["reason"] == "OBSERVED_PLACEMENT"
            assert child.planks == 3 and journal.ready()
            assert len(records(journal)) == 2 and all(r[2] == "OBSERVED" for r in records(journal))
            assert not any(goal.goal_id == "route:RETURN_HOME:self"
                           for goal in session.execution.capability.goals.values())
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
