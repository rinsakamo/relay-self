"""Value changes and preflight refusal through actual CRAFT Native adapter + Runtime."""
import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_c_creation import CreateChild
from test_v02_c_walk_native import WalkOnce
from test_v02_choice_restoration import ordinary_context_fit


class Work(CreateChild):
    def __init__(self, journal):
        self.ready = True
        super().__init__(journal)
    async def receive(self):
        msg = await super().receive()
        if not isinstance(msg, MineflayerObservation):
            return msg
        return replace(msg, snapshot=replace(msg.snapshot, creation=replace(
            msg.snapshot.creation, craft_ready=self.ready,
        )))
    async def send_observe(self, key):
        assert key.endswith(":before")
        self.probes.append(key)
        self.ready = False
        self.emit("probe", key)

async def run(root):
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "原木を板材に加工したい。", []))
    child = Work(journal)
    async def launch(*args, **kwargs):
        return child

    with pytest.MonkeyPatch.context() as m:
        m.setattr(MineflayerProcessSession, "launch", launch)
        model = WalkOnce()  # First real choice is CRAFT, any later real alternative is DEFER.
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT","PLACE"}))
        stop, worker, session = await started(root, model, body)
        p = session.perception
        ctx = session.execution.cognition.context
        cap = session.execution.capability

        def selectables():
            return [c.skill.skill_id for c in ordinary_context_fit(ctx)]
        def bound():
            return [c.skill.skill_id for c in cap.candidates()]
        async def snapshot(n=1):
            for _ in range(n):
                child.emit("inventory")
                await p.wait_through(child.seq)
            for _ in range(10):
                await asyncio.sleep(0)
            return dict(selects=len(model.decisions), bound=bound(), presentable=selectables(),
                        pending=session.execution.pending.is_set())
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            r, = events(session,"RUN_ENDED")
            assert r["reason"] == "STALE_TARGET" and r["outcome"] is None
            assert r["before"]["craft_ready"] == 1 and r["after"]["craft_ready"] == 0
            assert r["after"]["hand_ready"] == 1
            assert not child.sent and not records(journal)
            stale = await snapshot(4)
            assert stale == dict(selects=1, bound=[], presentable=[], pending=False)
            child.ready = True
            regained = await snapshot(20)
            assert regained == dict(selects=2, bound=["CRAFT"], presentable=["CRAFT"], pending=False)
            assert session.execution.defers == 1
            assert not child.sent and not records(journal)
            assert (await snapshot(20))["selects"] == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)


def test_same_craft_reoffered_after_fresh_ready_without_stock_change(tmp_path):
    asyncio.run(run(tmp_path / "self"))
