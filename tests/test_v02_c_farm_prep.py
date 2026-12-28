"""Normal Runtime using exact agricultural hand/soil evidence and independent growth/drop."""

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
from relay_v02.agro import AGRO_OPERATIONS, AgroProof, AgroView, HandTransfer
from relay_v02.observations import ObservedDrop, ObservedObjects
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild

LEVEL = "minecraft:overworld"
CELL = (1, 64, 0)


class FarmBackend(MockBackend):
    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        for op in ("PREPARE_HAND", "TILL", "SOW", "HARVEST", "ACQUIRE", "EAT"):
            for key, row in options.items():
                if isinstance(row, dict) and row["skill"]["operation"] == op:
                    return key
        return identifiers[-1]


class FarmChild(ScriptedChild):
    def __init__(self, journal, mode):
        super().__init__(journal)
        self.started.config = replace(CONFIG, agro=True, gather="acquire")
        self.mode = mode
        self.stage = "soil"
        self.stock = {9: ("carrot", 1), 10: ("iron_hoe", 1)}
        self.ref = None
        self.proof = None
        self.pickup = None
        self.birth = 0
        self.food = 10
        self.emit("health")

    def transfer(self):
        if self.stage == "soil":
            return HandTransfer(CELL, 10, 36, "iron_hoe", 1, None, 0)
        if self.stage == "tilled":
            return HandTransfer(CELL, 9, 36, "carrot", 1, "iron_hoe", 1)
        return None

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        s = row.snapshot
        key = row.request_id or ""
        pos = replace(s.position, x=0, y=64, z=0)
        proof = self.proof if self.ref and key.startswith(self.ref[:-7] + ":after:") else None
        count = sum(n for item, n in self.stock.values() if item == "carrot")
        agro = AgroView(
            LEVEL,
            1,
            count,
            count,
            CELL if self.stage == "seed" else None,
            CELL if self.stage == "mature" else None,
            proof,
            "carrot",
            CELL if self.stage == "hoe" else None,
            self.transfer(),
            ("iron_hoe", 36) if self.stage == "hoe" else None,
        )
        seen = self.stage == "dropped"
        near = (MineflayerEntityFact(8, "item", "other", 0.25, replace(pos, x=0.25)),) if seen else ()
        objects = (
            ObservedObjects(LEVEL, 1, (), (ObservedDrop(8, self.birth, "carrot"),))
            if seen
            else None
        )
        gather = (
            GatherObservation(self.pickup, LEVEL, 1, None, (Collection(8, self.birth, 1),))
            if self.stage == "picked"
            and self.pickup
            and key.startswith(self.pickup[:-7] + ":after:")
            else None
        )
        inventory = tuple(
            MineflayerInventoryItem(item, n, slot) for slot, (item, n) in self.stock.items()
        )
        return replace(
            row,
            snapshot=replace(
                s,
                position=pos,
                food=self.food,
                inventory=inventory,
                agro=agro,
                nearby_entities=near,
                nearby_entities_coverage=replace(
                    s.nearby_entities_coverage, candidate_count=len(near)
                ),
                observed_objects=objects,
                gather=gather,
            ),
        )

    async def send_observe(self, key):
        self.probes.append(key)
        if self.stage == "dropped" and key.endswith(":before"):
            self.pickup = key
        if self.stage == "dropped" and self.pickup and key.startswith(self.pickup[:-7] + ":after:"):
            self.stage = "picked"
            self.stock[11] = ("carrot", 1)
        self.emit("probe", key)

    async def send_agro(self, key, *, witness, cancel=False):
        effect = key.rsplit(":", 1)[1]
        self.sent.append(effect)
        self.ref = witness
        assert not cancel
        if effect == "prepare_farm_hand":
            plan = self.transfer()
            assert plan
            source = self.stock.pop(plan.source)
            hand = self.stock.pop(plan.hand, None)
            self.stock[plan.hand] = source
            if hand is not None:
                self.stock[plan.source] = hand
            self.stage = "hoe" if plan.item == "iron_hoe" else "seed"
            mistaken = replace(plan, source=11) if self.mode == "wrong-transfer" else plan
            self.proof = AgroProof(witness, effect, CELL, "carrot", mistaken)
        elif effect == "till_soil":
            assert self.stage == "hoe"
            self.stage = "tilled"
            self.proof = AgroProof(witness, effect, CELL, "carrot", tool=("iron_hoe", 36))
        elif effect == "sow_wheat":
            assert self.stage == "seed"
            self.stage = "planted"
            self.stock.pop(36)
            self.proof = AgroProof(witness, effect, CELL, "carrot")
        elif effect == "harvest_wheat":
            assert self.stage == "mature"
            self.stage = "dropped"
            self.proof = AgroProof(witness, effect, CELL, "carrot")
        else:
            raise AssertionError(effect)
        self.ack(key, effect)
        if effect == "harvest_wheat":
            self.birth = self.seq

    async def send_equip_item(self, key, *, witness, item_name):
        assert self.stage == "picked" and item_name == "carrot"
        self.sent.append("equip")
        self.ack(key, "equip_item")

    async def send_consume_held(self, key, *, witness):
        self.sent.append("consume")
        self.stock.pop(11)
        self.food += 3
        self.stage = "eaten"
        self.ack(key, "consume_held")


@pytest.mark.parametrize("mode", ["direct", "wrong-transfer"])
def test_farm_cycle_normal_runtime(tmp_path, monkeypatch, mode):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(
            root / "world.sqlite3", create(root, "食物を作る。", [], world="minecraft")
        )
        child = FarmChild(journal, mode)

        async def launch(*a, **k):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(
            child.started.config, journal=journal, operations=AGRO_OPERATIONS | {"ACQUIRE", "EAT"}
        )
        stop, worker, session = await started(root, FarmBackend(), body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= (4 if mode == "direct" else 1))
            rows = events(session, "RUN_ENDED")
            if mode != "direct":
                assert rows[0]["outcome"] != "SUCCESS" and child.sent == ["prepare_farm_hand"]
                return
            assert [r["reason"] for r in rows[:4]] == [
                "OBSERVED_FARM_HAND",
                "OBSERVED_TILLED",
                "OBSERVED_FARM_HAND",
                "OBSERVED_SOW",
            ]
            from relay_v02.observed_effects import measured_effect
            for row in (rows[0], rows[2]):
                proof = measured_effect(row["operation"], row["target"], row["native_evidence"], row["request_id"])
                assert proof is not None and 9 <= proof["source_slot"] <= 35 and 36 <= proof["hand_slot"] <= 44
            assert child.stage == "planted" and not any(
                r["reason"] == "OBSERVED_HARVEST" for r in rows
            )
            # The simulator explicitly publishes genuine new mature crop evidence;
            # SOW never itself makes a crop mature or creates food stock.
            child.stage = "mature"
            child.emit("health")
            await until(lambda: len(events(session, "RUN_ENDED")) >= 7)
            rows = events(session, "RUN_ENDED")
            assert [r["reason"] for r in rows[4:7]] == [
                "OBSERVED_HARVEST",
                "OBSERVED_PICKUP",
                "OBSERVED_CONSUMPTION",
            ]
            assert child.food == 13 and all(row[2] == "OBSERVED" for row in records(journal))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
