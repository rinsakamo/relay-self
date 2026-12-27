"""Two independently witnessed CREATE/PLACE transactions in the normal Runtime."""

import asyncio
from dataclasses import replace

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_c_creation import CreateChild


class VerticalChild(CreateChild):
    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation) or not row.snapshot.creation:
            return row
        view = row.snapshot.creation
        if (view.readback is not None and view.readback.effect == "place_oak_plank"
                and view.readback.cell.y == 64):
            # This typed, currently qualified upper cell is the projection
            # established by the independently tested Native provider.
            self.site = replace(self.site, y=65)
            row = replace(row, snapshot=replace(row.snapshot, creation=replace(view, site=self.site)))
        return row


def test_normal_runtime_selects_each_incremental_cell(tmp_path, monkeypatch):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "材木で作りたい", []))
        child = VerticalChild(journal)

        async def launch(*_args, **_kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT", "PLACE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            child.emit("health")
            await until(lambda: len(events(session, "RUN_ENDED")) >= 3)
            ended = events(session, "RUN_ENDED")
            assert [r["skill_id"] for r in ended] == ["CRAFT", "PLACE", "PLACE"]
            assert [r["target"] for r in ended[1:]] == [
                "minecraft:overworld@1:1:64:0", "minecraft:overworld@1:1:65:0",
            ]
            assert [r["reason"] for r in ended[1:]] == ["OBSERVED_PLACEMENT"] * 2
            assert child.sent == ["craft_oak_planks", "place_oak_plank", "place_oak_plank"]
            assert child.planks == 2
            record_rows = records(journal)
            assert len(record_rows) == 3 and all(r[2] == "OBSERVED" for r in record_rows)
            assert journal.ready()
            for _ in range(5):
                child.emit("health")
                await session.perception.wait_through(child.seq)
            assert len(events(session, "RUN_ENDED")) == 3
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
