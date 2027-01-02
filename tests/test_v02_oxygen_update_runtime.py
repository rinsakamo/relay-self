"""An independently delivered own-air physiology frame wakes normal cognition or urgent Reflex."""
import asyncio

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from relay_v02.survival import BREATHING_GOAL
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_swim_runtime import SETTINGS, WaterChild


@pytest.mark.parametrize(("oxygen", "goal", "emergency"), [(10, BREATHING_GOAL, False), (5, "reflex:breathing", True)])
def test_known_low_oxygen_health_frame_enables_surface_without_movement(tmp_path, monkeypatch, oxygen, goal, emergency):
    async def case():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "呼吸を確かめたい。", []))
        child = WaterChild(journal, "unknown")

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(SETTINGS, journal=journal, operations=frozenset({"MOVE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            p = session.perception
            assert p.get("BodyOxygen").state.value is None
            assert p.get("BodySubmerged").state.value == 1
            assert not child.sent and journal.ready()
            # Native bridge now emits a physiological health observation on
            # this kind of accepted own-air metadata change. No move, health
            # damage, inventory, timer or explicit probe is needed to wake L1 or urgent L0.
            child.oxygen = oxygen
            child.emit("health")
            await p.wait_through(child.seq)
            await until(lambda: any(row.get("goal_id") == goal
                                    for row in events(session, "RUN_ENDED")))
            row, = [r for r in events(session, "RUN_ENDED") if r.get("goal_id") == goal]
            assert (row["outcome"], row["reason"]) == ("SUCCESS", "OBSERVED_BREATHABLE_ESCAPE")
            assert len(child.sent) == 1 and child.sent[0][1] == "surface"
            assert child.swim_modes == [emergency]
            assert p.get("BodySubmerged").state.value == 0 and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
