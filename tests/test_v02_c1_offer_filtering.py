"""Actual Runtime/LiveBody: a failed passive pickup cannot hide another exact drop."""

import asyncio
from dataclasses import replace

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEntityFact, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_gather import _pickup_bindings
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.observations import ObservedDrop, ObservedObjects
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_move import CONFIG, ScriptedChild


class TwoDrops(ScriptedChild):
    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation) or row.seq < 2:
            return row
        s = row.snapshot
        near = tuple(
            MineflayerEntityFact(i, "item", "other", d, s.position) for i, d in ((8, 0.2), (9, 0.6))
        )
        drops = (ObservedDrop(8, 2, "wheat_seeds"), ObservedDrop(9, 2, "birch_log"))
        return replace(
            row,
            snapshot=replace(
                s,
                inventory=(),
                nearby_entities=near,
                nearby_entities_coverage=replace(s.nearby_entities_coverage, candidate_count=2),
                observed_objects=ObservedObjects("minecraft:overworld", 1, (), drops),
            ),
        )

    async def send_observe(self, key):
        self.probes.append(key)
        self.emit("probe", key)


def test_second_material_offer_after_failed_first(tmp_path, monkeypatch):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "材料を集める。", []))
        child = TwoDrops(journal)
        child.started.config = replace(CONFIG, gather="acquire")

        async def launch(*a, **kw):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"ACQUIRE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            child.emit("health")
            await until(lambda: len(events(session, "RUN_ENDED")) >= 1)
            ended = events(session, "RUN_ENDED")[0]
            assert ended["skill_id"] == "PICKUP" and ended["reason"] == "PICKUP_UNCONFIRMED"
            binding = _pickup_bindings(body.channel.latest)
            assert len(binding) == 2 and ended["target"] == binding[0][1]
            assert body._eligible("ACQUIRE", binding[1][1], body.channel.latest)
            for _ in range(12):
                child.emit("health")
                await session.perception.wait_through(child.seq)
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            second = events(session, "RUN_ENDED")[1]
            assert second["target"] == binding[1][1] and second["reason"] == "PICKUP_UNCONFIRMED"
            for _ in range(12):
                child.emit("health")
                await session.perception.wait_through(child.seq)
            await asyncio.sleep(0.1)
            assert len(events(session, "RUN_ENDED")) == 2
            assert not session.perception.body_frame.gather_offers
            assert child.sent == [] and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
