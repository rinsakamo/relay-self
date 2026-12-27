"""Data-driven material targets through ordinary Runtime + scripted Native transport."""

import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerEntityFact,
    MineflayerInventoryItem,
    MineflayerObservation,
)
from adapters.mineflayer.v02_creation import CreationView
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_gather import Collection, GatherObservation
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.observations import ObservedDrop, ObservedObjects
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_creation import CreateChild
from test_v02_gather_runtime import LEVEL, GatherChild


class BirchChild(CreateChild):
    async def receive(self):
        msg = await super().receive()
        if not isinstance(msg, MineflayerObservation):
            return msg
        inv = tuple(
            replace(i, name=i.name.replace("oak_", "birch_")) for i in msg.snapshot.inventory
        )
        proof = msg.snapshot.creation.readback
        if proof is not None:
            proof = replace(proof, recipe="birch_planks")
        return replace(
            msg,
            snapshot=replace(
                msg.snapshot,
                inventory=inv,
                creation=CreationView(
                    self.logs > 0, None, proof, "birch_planks" if self.logs > 0 else None
                ),
            ),
        )


@pytest.mark.parametrize("failure", [None, "foreign-witness"])
def test_birch_craft_runtime_correlated_recipe(tmp_path, monkeypatch, failure):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "材料を加工する。", []))
        child = BirchChild(journal, failure)
        child.started.config = replace(child.started.config, creation="craft")

        async def launch(*a, **k):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT"}))
        stop, worker, session = await started(root, MockBackend(), body)
        if isinstance(child, MaterialDropChild):
            child.emit("health")
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 1)
            ended = events(session, "RUN_ENDED")[0]
            assert ended["target"] == "birch_planks"
            assert ended["outcome"] == ("SUCCESS" if failure is None else "UNKNOWN")
            assert child.sent == [
                "craft_oak_planks"
            ]  # legacy operation spelling, recipe is bound by exact probe
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())


class MaterialDropChild(GatherChild):
    def __init__(self, journal, item, mode):
        super().__init__(journal, mode)
        self.item = item
        self.picked = False
        self.before = None

    async def receive(self):
        # Normal Session/Native row path; this fixture starts with an actual
        # witnessed resource drop instead of fabricating it from HARVEST ACK.
        row = await super(GatherChild, self).receive()
        if not isinstance(row, MineflayerObservation):
            return row
        s = row.snapshot
        request = row.request_id or ""
        if row.seq < 2:
            return row
        near = () if self.picked else (MineflayerEntityFact(8, "item", "other", 0.25, s.position),)
        drops = () if self.picked else (ObservedDrop(8, 2, self.item),)
        held = (MineflayerInventoryItem(name=self.item, count=3, slot=10),) if self.picked else ()
        proof = (
            GatherObservation(self.before, LEVEL, 1, None, (Collection(8, 2, 3),))
            if self.picked and ":after:" in request and self.mode != "other-collector"
            else None
        )
        return replace(
            row,
            snapshot=replace(
                s,
                inventory=held,
                gather=proof,
                nearby_entities=near,
                nearby_entities_coverage=replace(
                    s.nearby_entities_coverage, candidate_count=len(near)
                ),
                observed_objects=ObservedObjects(LEVEL, 1, (), drops) if drops else None,
            ),
        )

    async def send_observe(self, key):
        self.probes.append(key)
        if key.endswith(":before"):
            self.before = key
        if ":after:" in key:
            self.picked = True
        self.emit("probe", key)


@pytest.mark.parametrize("item", ["wheat", "wheat_seeds", "birch_log"])
@pytest.mark.parametrize("mode", ["direct", "other-collector"])
def test_pickup_material_runtime_requires_own_correlated_collection(
    tmp_path, monkeypatch, item, mode
):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "材料を集める。", []))
        child = MaterialDropChild(journal, item, mode)
        child.started.config = replace(child.started.config, gather="acquire")

        async def launch(*a, **k):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"ACQUIRE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        if isinstance(child, MaterialDropChild):
            child.emit("health")
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 1)
            result = events(session, "RUN_ENDED")[0]
            assert result["skill_id"] == "PICKUP"
            assert (result["outcome"] == "SUCCESS") == (mode == "direct")
            assert child.sent == []
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())


class BirchPlaceChild(CreateChild):
    def __init__(self, journal, failure):
        super().__init__(journal, failure)
        self.site = replace(self.site, material="birch_planks")
        self.logs, self.planks = 0, 4

    async def receive(self):
        msg = await super().receive()
        if not isinstance(msg, MineflayerObservation):
            return msg
        inventory = tuple(
            replace(item, name=item.name.replace("oak_", "birch_"))
            for item in msg.snapshot.inventory
        )
        view = msg.snapshot.creation
        if view.readback is not None and self.failure == "wrong-kind":
            view = replace(
                view,
                readback=replace(
                    view.readback, cell=replace(view.readback.cell, material="spruce_planks")
                ),
            )
        return replace(msg, snapshot=replace(msg.snapshot, inventory=inventory, creation=view))


@pytest.mark.parametrize("failure", [None, "wrong-kind"])
def test_birch_place_runtime_correlated_material_and_cell(tmp_path, monkeypatch, failure):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "板材を置きたい。", []))
        child = BirchPlaceChild(journal, failure)
        child.started.config = replace(child.started.config, creation="place")

        async def launch(*a, **k):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"PLACE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 1)
            result = events(session, "RUN_ENDED")[0]
            assert result["target"].endswith("#birch_planks")
            assert result["outcome"] == ("SUCCESS" if failure is None else "UNKNOWN")
            assert child.sent == ["place_oak_plank"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
