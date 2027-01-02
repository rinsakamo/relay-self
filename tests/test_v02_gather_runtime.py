"""Unmodified ordinary Runtime entry; mock inference/transport, live SQLite."""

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
from relay_v02.observations import ObservedBlock, ObservedDrop, ObservedObjects
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild

LEVEL = "minecraft:overworld"
CELL = (0, 65, 4)


class GatherChild(ScriptedChild):
    def __init__(self, journal, mode):
        super().__init__(journal)
        self.mode = mode
        self.started.config = replace(CONFIG, gather="both")
        self.broken = self.picked = False
        self.before = None

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        s = row.snapshot
        drops, near, block, proof, held = (), (), (), None, ()
        request = row.request_id or ""
        if not self.broken:
            block = (ObservedBlock(*CELL, "oak_log"),)
        elif not self.picked and self.mode != "local_only":
            # Same nearby registry entity, with exact recorded birth.
            drops = (ObservedDrop(8, 2, "oak_log"),)
            near = (MineflayerEntityFact(8, "item", "other", 0.25, s.position),)
        if self.broken and not self.picked and ":after:" in request and self.mode != "local_only":
            proof = GatherObservation(self.before, LEVEL, 1, CELL, ())
        if self.picked:
            held = (MineflayerInventoryItem(name="oak_log", count=1, slot=10),)
            if ":after:" in request and self.mode != "unsourced_pickup":
                proof = GatherObservation(self.before, LEVEL, 1, None, (Collection(8, 2, 1),))
        return replace(
            row, snapshot=replace(
                s, inventory=held, gather=proof, nearby_entities=near,
                nearby_entities_coverage=replace(s.nearby_entities_coverage, candidate_count=len(near)),
                observed_objects=ObservedObjects(LEVEL, 1, block, drops) if block or drops else None,
            ),
        )

    async def send_observe(self, key):
        self.probes.append(key)
        if key.endswith(":before"):
            self.before = key
        if self.broken and self.mode != "local_only" and ":after:" in key and records(self.journal)[0][2] == "OBSERVED":
            self.picked = True
        self.emit("probe", key)

    async def send_dig_block(self, key, *, witness, cell):
        assert witness == self.before and cell == CELL
        assert records(self.journal)[0][2] == "PREPARED_UNRESOLVED"
        self.sent.append("dig_block")
        self.broken = True
        self.ack(key, "dig_block")


@pytest.mark.parametrize("mode", ("both", "local_only", "unsourced_pickup"))
def test_ordinary_select_gathers_only_evidenced_material(tmp_path, monkeypatch, mode):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
    child = GatherChild(journal, mode)

    async def launch(config, **_):
        assert config == child.started.config
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    body = LiveBody(child.started.config, journal=journal, operations=frozenset({"DIG", "ACQUIRE"}))

    async def run():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == (1 if mode == "local_only" else 2))
            assert child.sent == ["dig_block"]  # Pickup never sends a game command.
            assert len(child.readers) == 1
            ends = events(session, "RUN_ENDED")
            assert ends[0]["skill_id"] == "DIG", [(e["skill_id"], e["reason"]) for e in ends]
            if mode == "local_only":
                assert ends[0]["outcome"] == "UNKNOWN"
                assert not journal.ready()
            else:
                assert ends[0]["reason"] == "OBSERVED_BLOCK_REMOVAL"
                assert ends[0]["native_evidence"]["observed_types"] == [["block", "oak_log"]]
                assert ends[1]["skill_id"] == "PICKUP"
                if mode == "both":
                    assert ends[1]["reason"] == "OBSERVED_PICKUP"
                    assert ends[1]["native_evidence"]["observed_types"] == [["item", "oak_log"]]
                    assert ends[1]["native_evidence"]["ack"] is None
                else:
                    assert ends[1]["reason"] == "PICKUP_UNCONFIRMED"
                assert journal.ready()
                assert json.loads(records(journal)[0][-1])["facts"]["block"] == list(CELL)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_nonprimary_dig_is_bound_and_executed_by_actual_runtime(tmp_path, monkeypatch):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root/"world.sqlite3", create(root,"手元に必要な材料を集めたい。", []))
        grass = (1, 65, 3)

        class MultiChild(GatherChild):
            async def receive(self):
                row = await ScriptedChild.receive(self)
                if not isinstance(row, MineflayerObservation):
                    return row
                blocks = (ObservedBlock(*CELL,"oak_log"),)
                if not self.broken:
                    blocks += (ObservedBlock(*grass,"short_grass"),)
                request = row.request_id or ""
                proof = GatherObservation(self.before,LEVEL,1,grass,()) if self.broken and ":after:" in request else None
                return replace(row, snapshot=replace(row.snapshot,
                    inventory=(MineflayerInventoryItem("oak_log",1,10),), gather=proof,
                    observed_objects=ObservedObjects(LEVEL,1,blocks,())))

            async def send_observe(self,key):
                self.probes.append(key)
                if key.endswith(":before"):
                    self.before = key
                self.emit("probe",key)

            async def send_dig_block(self,key,*,witness,cell):
                assert witness == self.before and cell == grass
                assert records(self.journal)[0][2] == "PREPARED_UNRESOLVED"
                self.sent.append(cell)
                self.broken = True
                self.ack(key,"dig_block")

        class SeedMotive(MockBackend):
            prompts=[]
            async def select(self,prompt,identifiers):
                options=json.loads(prompt)["options"]
                self.prompts.append(options)
                return next((key for key, row in options.items() if row!="DEFER"
                             and row.get("observed_target_kind")=="short_grass"), identifiers[-1])

        child = MultiChild(journal,"both")
        async def launch(*args,**kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
        body=LiveBody(child.started.config,journal=journal,operations=frozenset({"DIG","ACQUIRE"}))
        model=SeedMotive()
        stop,worker,session=await started(root,model,body)
        try:
            await until(lambda: bool(events(session,"RUN_ENDED")))
            options=[r for r in model.prompts[0].values() if r!="DEFER"]
            assert [r["observed_target_kind"] for r in options] == ["oak_log","short_grass"]
            assert child.sent == [grass]
            end=events(session,"RUN_ENDED")[0]
            assert end["reason"]=="OBSERVED_BLOCK_REMOVAL" and journal.ready()
            assert json.loads(records(journal)[0][-1])["facts"]["block"]==list(grass)
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())
