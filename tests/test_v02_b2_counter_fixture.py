"""Offline COUNTER using independent measured ordinary hits and CPU Native."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerEntityFact,
    MineflayerEntityHurt,
    MineflayerObservation,
    MineflayerWaterState,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.equipment import EquipmentView
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import DamageEvent, Frame, State
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_b2_choices import npc
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild
from test_v02_b2_self_damage import enqueue

COUNTER_CONFIG = replace(CONFIG, equipment=True)
PATTERN = "COUNTER"


def meter(p, seq, *, entity=7, since=1, health=12, **readiness):
    f = npc(p, seq, entity=entity, since=since, **readiness)
    return replace(f, percepts=f.percepts + (State("BodyHealth", health),))


def incoming(p, seq, source=DamageEvent(7, 1), **identity):
    frame = Frame(p.self_id, p.session_id, seq, p.body_frame.observed_at + 1, (), damage=source)
    return p.receive(replace(frame, **identity))


def history(continuity, name, source="Reflex"):
    return [row["payload"] for row in continuity.history
            if row["event_type"] == name and row["source"] == source]


class Choices(MockBackend):
    def __init__(self, *, hits=0):
        self.hits = hits

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        if self.hits:
            attack = next((key for key, row in options.items()
                           if row != "DEFER" and row["skill"]["operation"] == "ATTACK"), None)
            if attack:
                self.hits -= 1
                return attack
        return identifiers[-1]


class CounterChild(ScriptedChild):
    """One and the same observed mob, dry body and explicitly empty gear.

    Success only follows a correlated actual attack ACK+hurt+fresh readback
    from the CPU Native fixture; the Self learns via its ordinary L1 path.
    """
    def __init__(self, journal):
        super().__init__(journal)
        self.started.config = COUNTER_CONFIG
        self.bread = 0
        self.distance = 2.
        self.birth = 1
        self.health = 20
        self.emit("health")

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation) or row.snapshot.health <= 0:
            return row
        snap = row.snapshot
        mob = MineflayerEntityFact(7, "zombie", "hostile", self.distance,
                                   replace(snap.position, x=snap.position.x + self.distance),
                                   born_seq=self.birth)
        return replace(row, snapshot=replace(
            snap, inventory=(), equipment=EquipmentView((0,) * 40),
            water_state=MineflayerWaterState(False, False, True, None),
            nearby_entities=(mob,),
            nearby_entities_coverage=replace(snap.nearby_entities_coverage, candidate_count=1),
            observed_objects=ObservedObjects("minecraft:overworld", self.spawn_seq,
                                             (ObservedBlock(1, 63, 1, "dirt"),), ()),
        ))

    async def send_attack_entity(self, key, *, witness, entity_id, seen_since):
        assert (entity_id, seen_since) == (7, self.birth)
        assert records(self.journal)[-1][:3] == ("ATTACK", f"7:{self.birth}", "PREPARED_UNRESOLVED")
        assert witness == self.probes[-1]
        self.sent.append("attack")
        self.ack(key, "attack_entity")
        self.seq += 1
        self.inbox.put_nowait(MineflayerEntityHurt("native", self.seq, 7, 10, 10, witness))


def setup_counter(root, monkeypatch):
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", [], world="minecraft"))
    child = CounterChild(journal)

    async def launch(*args, **kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    return LiveBody(COUNTER_CONFIG, journal=journal, operations=frozenset({"ATTACK", "USE", "UNUSE"})), child


async def train(session, child, model, hits=2):
    appraisal = session.execution.capability.exploration.appraisal
    for count in range(1, hits + 1):
        model.hits = 1
        child.distance = 2. if count == 1 else 1.
        child.emit("entities")
        await session.perception.wait_through(child.seq)
        await until(lambda: len(child.sent) == count and not session.execution.runs)
        assert records(child.journal)[-1][2] == "OBSERVED"
    assert appraisal.reflex_counter_ready("7:1") == (hits == 2)


@pytest.mark.parametrize("case", ["unknown", "different", "low_health", "no_experience", "favorable"])
def test_normal_counter_source_and_evidence(tmp_path, monkeypatch, case):
    async def run():
        root = tmp_path / "self"
        body, child = setup_counter(root, monkeypatch)
        backend = Choices()
        stop, worker, session = await started(root, backend, body, explore_regions=False)
        try:
            if case != "no_experience":
                await train(session, child, backend)
            if case == "low_health":
                child.health = 8
                child.emit("health")
                await session.perception.wait_through(child.seq)
            before = len(child.sent)
            hit = enqueue(child, **({"source": 8} if case == "different" else
                                    {"source": 9} if case == "unknown" else {}))
            # Unknown source is tested with the genuine unbound transport projection;
            # use a nonmatching source identity rather than a future generation.
            await session.perception.wait_through(hit.seq)
            if case == "favorable":
                await until(lambda: history(session.individual.continuity, "RUN_ENDED"))
                (end,) = history(session.individual.continuity, "RUN_ENDED")
                assert end["pattern_id"] == PATTERN and end["reason"] == "OBSERVED_HIT"
                assert len(child.sent) == before + 1
            else:
                await asyncio.sleep(.03)
                assert len(child.sent) == before
                assert not history(session.individual.continuity, "RUN_STARTED")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
