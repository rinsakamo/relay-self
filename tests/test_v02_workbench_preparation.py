"""Actual 2x2 candidate/readback -> concrete table placement; no 3x3 effect."""

import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerInventoryItem, MineflayerObservation
from adapters.mineflayer.v02_creation import CreateReadback, CreationView, PlaceCell
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild


class WorkbenchChild(ScriptedChild):
    def __init__(self, journal, mode):
        super().__init__(journal)
        self.started.config = replace(CONFIG, creation="both")
        self.mode = mode
        self.phase = "boards"
        self.proof = None
        self.site = PlaceCell("minecraft:overworld", 1, 1, 64, 0, "crafting_table")

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        inv = (
            (MineflayerInventoryItem("oak_planks", 4, 9),)
            if self.phase == "boards"
            else (
                (MineflayerInventoryItem("crafting_table", 1, 10),) if self.phase == "table" else ()
            )
        )
        view = CreationView(
            self.phase == "boards",
            self.site if self.phase == "table" else None,
            self.proof,
            "crafting_table#oak_planks" if self.phase == "boards" else None,
        )
        return replace(row, snapshot=replace(row.snapshot, inventory=inv, creation=view))

    async def send_creation(self, key, *, witness, effect_name):
        self.sent.append(effect_name)
        self.ack(key, effect_name)
        if effect_name == "craft_oak_planks":
            assert self.phase == "boards"
            self.phase = "table"
            self.proof = CreateReadback(
                witness,
                effect_name,
                0,
                1,
                None,
                "stick#oak_planks" if self.mode == "wrong-recipe" else "crafting_table#oak_planks",
            )
        else:
            assert self.phase == "table"
            self.phase = "placed"
            self.proof = CreateReadback(witness, effect_name, 0, 0, self.site)


@pytest.mark.parametrize("mode", ["direct", "wrong-recipe"])
def test_existing_skill_crafts_variant_and_places_actual_crafting_table(
    tmp_path, monkeypatch, mode
):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "作業台を作る。", []))
        child = WorkbenchChild(journal, mode)

        async def launch(*a, **k):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(
            child.started.config, journal=journal, operations=frozenset({"CRAFT", "PLACE"})
        )
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= (2 if mode == "direct" else 1))
            ended = events(session, "RUN_ENDED")
            assert ended[0]["target"] == "crafting_table#oak_planks"
            if mode == "direct":
                assert [r["reason"] for r in ended[:2]] == ["OBSERVED_CRAFT", "OBSERVED_PLACEMENT"]
                assert ended[1]["target"].endswith("#crafting_table")
                assert all(row[2] == "OBSERVED" for row in records(journal))
            else:
                assert ended[0]["outcome"] != "SUCCESS" and child.sent == ["craft_oak_planks"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
