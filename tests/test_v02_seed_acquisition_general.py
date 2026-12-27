import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.observations import ObservedBlock, ObservedDrop
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_gather_runtime import GatherChild


class SeedChild(GatherChild):
    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        s = row.snapshot
        objects = s.observed_objects
        if objects is not None:
            objects = replace(
                objects,
                blocks=tuple(ObservedBlock(*b.key[:3], "short_grass") for b in objects.blocks),
                drops=tuple(
                    ObservedDrop(d.entity_id, d.born_seq, "wheat_seeds") for d in objects.drops
                ),
            )
        inv = tuple(replace(i, name="wheat_seeds") for i in s.inventory)
        return replace(row, snapshot=replace(s, observed_objects=objects, inventory=inv))


@pytest.mark.parametrize("mode", ["both", "local_only", "unsourced_pickup"])
def test_observed_short_grass_dig_and_independent_seed_pickup(tmp_path, monkeypatch, mode):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "種を集める。", []))
        child = SeedChild(journal, mode)

        async def launch(*a, **k):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(
            child.started.config, journal=journal, operations=frozenset({"DIG", "ACQUIRE"})
        )
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(
                lambda: len(events(session, "RUN_ENDED")) >= (1 if mode == "local_only" else 2)
            )
            ended = events(session, "RUN_ENDED")
            assert child.sent == ["dig_block"]
            if mode == "both":
                assert [r["reason"] for r in ended[:2]] == [
                    "OBSERVED_BLOCK_REMOVAL",
                    "OBSERVED_PICKUP",
                ]
            else:
                assert not any(r["reason"] == "OBSERVED_PICKUP" for r in ended)
            assert all(row[0] == "DIG" for row in records(journal))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
