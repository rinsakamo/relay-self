"""The normal Runtime/LiveBody EAT path uses the same actual item and WAL."""
import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import GameChild, records
from test_v02_b2_live_move import CONFIG


@pytest.mark.parametrize("kind", ["chicken", "rabbit", "cooked_salmon", "melon_slice"])
def test_actual_runtime_edible_observation_and_same_item_settlement(tmp_path, monkeypatch, kind):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", [], world="minecraft"))

    class Food(GameChild):
        async def receive(self):
            row = await super().receive()
            if isinstance(row, MineflayerObservation):
                inv = tuple(replace(i, name=kind) if i.name == "bread" else i
                            for i in row.snapshot.inventory)
                row = replace(row, snapshot=replace(row.snapshot, inventory=inv))
            return row

        async def send_equip_item(self, key, *, witness, item_name):
            assert records(self.journal) == [("EAT", kind, "PREPARED_UNRESOLVED", None)]
            assert witness == self.probes[-1] and item_name == kind
            self.sent.append("equip")
            self.ack(key, "equip_item")

    child = Food(journal, "eat")

    async def launch(*args, **kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)

    async def scenario():
        body = LiveBody(CONFIG, journal=journal, operations=frozenset({"EAT"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            ended = events(session, "RUN_ENDED")[0]
            assert ended["outcome"] == "SUCCESS"
            assert records(journal)[0][:3] == ("EAT", kind, "OBSERVED")
            assert child.sent == ["equip", "consume"]
            assert journal.ready()
            assert session.perception.get("Inventory", kind).state.value == 0
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
