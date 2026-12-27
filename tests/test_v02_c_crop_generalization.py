"""Observed crop -> independent food drop -> existing PICKUP/EAT, real Runtime/WAL."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerEntityFact,
    MineflayerInventoryItem,
    MineflayerObservation,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_gather import Collection, GatherObservation
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.agro import AgroProof, AgroView
from relay_v02.observations import ObservedDrop, ObservedObjects
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild

LEVEL = "minecraft:overworld"
CELL = (1, 64, 0)


class PreferWork(MockBackend):
    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        for skill in ("HARVEST", "PICKUP", "EAT"):
            for key, row in options.items():
                if isinstance(row, dict) and row["skill"]["skill_id"] == skill:
                    return key
        return identifiers[-1]


class CarrotChild(ScriptedChild):
    def __init__(self, journal, mode):
        super().__init__(journal)
        self.started.config = replace(CONFIG, agro=True, gather="acquire")
        self.mode = mode
        self.stage = "mature"
        self.stock = 0
        self.food = 10
        self.harvest_witness = self.pickup_witness = None
        self.birth = 0
        self.emit("health")

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        s = row.snapshot
        request = row.request_id or ""
        proof = (
            AgroProof(self.harvest_witness, "harvest_wheat", CELL, "carrot")
            if self.harvest_witness and request.startswith(self.harvest_witness[:-7] + ":after:")
            else None
        )
        agro = AgroView(
            LEVEL,
            1,
            self.stock,
            self.stock,
            None,
            CELL if self.stage == "mature" else None,
            proof,
            "carrot",
        )
        position = replace(s.position, x=0, y=64, z=0)
        drop = self.stage == "dropped"
        near = (MineflayerEntityFact(8, "item", "other", 0.25, replace(position, x=0.25)),) if drop else ()
        objects = (
            ObservedObjects(LEVEL, 1, (), (ObservedDrop(8, self.birth, "carrot"),))
            if drop
            else None
        )
        collected = (
            GatherObservation(self.pickup_witness, LEVEL, 1, None, (Collection(8, self.birth, 1),))
            if (
                self.stage == "picked"
                and self.pickup_witness
                and request.startswith(self.pickup_witness[:-7] + ":after:")
                and self.mode != "other-collector"
            )
            else None
        )
        inventory = (MineflayerInventoryItem("carrot", self.stock, 9),) if self.stock else ()
        return replace(
            row,
            snapshot=replace(
                s,
                food=self.food,
                position=position,
                inventory=inventory,
                agro=agro,
                nearby_entities=near,
                nearby_entities_coverage=replace(
                    s.nearby_entities_coverage, candidate_count=len(near)
                ),
                observed_objects=objects,
                gather=collected,
            ),
        )

    async def send_observe(self, key):
        self.probes.append(key)
        if self.stage == "dropped" and key.endswith(":before"):
            self.pickup_witness = key
        if (
            self.stage == "dropped"
            and self.pickup_witness
            and key.startswith(self.pickup_witness[:-7] + ":after:")
        ):
            self.stage = "picked"
            if self.mode != "other-collector":
                self.stock = 1
        self.emit("probe", key)

    async def send_agro(self, key, *, witness, cancel=False):
        assert not cancel and self.stage == "mature" and key.endswith(":harvest_wheat")
        self.harvest_witness = witness
        self.sent.append("harvest")
        self.ack(key, "harvest_wheat")
        self.stage = "dropped" if self.mode != "no-drop" else "empty"
        self.birth = self.seq

    async def send_equip_item(self, key, *, witness, item_name):
        assert self.stock == 1 and item_name == "carrot" and self.stage == "picked"
        self.sent.append("equip")
        self.ack(key, "equip_item")

    async def send_consume_held(self, key, *, witness):
        assert self.stock == 1 and self.stage == "picked"
        self.sent.append("consume")
        self.stock = 0
        self.food += 3
        self.stage = "eaten"
        self.ack(key, "consume_held")


@pytest.mark.parametrize("mode", ["direct", "other-collector", "no-drop"])
def test_carrot_harvest_pickup_eat_ordinary_runtime(tmp_path, monkeypatch, mode):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(
            root / "world.sqlite3", create(root, "体調を整える。", [], world="minecraft")
        )
        child = CarrotChild(journal, mode)

        async def launch(*a, **k):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(
            child.started.config,
            journal=journal,
            operations=frozenset({"HARVEST", "SOW", "ACQUIRE", "EAT"}),
        )
        stop, worker, session = await started(root, PreferWork(), body)
        try:
            expected = {"direct": 3, "other-collector": 2, "no-drop": 1}[mode]
            await until(lambda: len(events(session, "RUN_ENDED")) >= expected)
            rows = events(session, "RUN_ENDED")
            assert rows[0]["target"].endswith("#carrot")
            assert rows[0]["reason"] == "OBSERVED_HARVEST"
            if mode == "direct":
                assert [r["reason"] for r in rows[:3]] == [
                    "OBSERVED_HARVEST",
                    "OBSERVED_PICKUP",
                    "OBSERVED_CONSUMPTION",
                ]
                assert child.sent == ["harvest", "equip", "consume"] and child.food == 13
                assert all(row[2] == "OBSERVED" for row in records(journal))
            else:
                assert child.sent == ["harvest"] and child.stock == 0 and child.food == 10
                assert not any(
                    r["reason"] in ("OBSERVED_PICKUP", "OBSERVED_CONSUMPTION") for r in rows
                )
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
