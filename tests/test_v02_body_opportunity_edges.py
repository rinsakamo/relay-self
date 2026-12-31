"""Newly presentable physical choices wake the real Runtime, not a raw tick."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerEntityFact,
    MineflayerPosition,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockWorldBody, Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import incoming
from test_v02_c_walk_native import CONFIGURED, WalkChild, WalkOnce, offer
from test_v02_c_walk_runtime import Trace


class MovingThreat(WalkChild):
    def __init__(self, journal, case="stalled", *, species="creeper", distance=1.7):
        self.side = 1
        self.species = species
        self.distance = distance
        self.nutrition = 20
        super().__init__(journal, case)

    def emit(self, kind, request_id=None):
        self.seq += 1
        row = incoming(self.seq, site=self.site, kind=kind, z=self.coords[1])
        row["snapshot"]["position"]["x"] = self.coords[0]
        row["snapshot"]["food"] = self.nutrition
        row["snapshot"]["time"]["time_of_day"] = 13_000 + self.tick
        if request_id:
            row["request_id"] = request_id
        parsed = parse_mineflayer_line(json.dumps(row), move=CONFIGURED.move)
        x, z = self.coords
        mobs = () if self.side == 0 else (MineflayerEntityFact(
            99, self.species, "hostile", self.distance, MineflayerPosition(x + self.side * self.distance, 64, z),
        ),)
        snapshot = replace(parsed.snapshot, nearby_entities=mobs, nearby_entities_coverage=replace(
            parsed.snapshot.nearby_entities_coverage, candidate_count=len(mobs),
        ))
        self.inbox.put_nowait(replace(parsed, snapshot=snapshot))
        return self.seq


@pytest.mark.parametrize(("name", "distance"), [("creeper", 1.7), ("creeper", 5), ("skeleton", 10)])
def test_new_retreat_clearance_is_a_decision_edge_at_the_same_threat(tmp_path, monkeypatch, name, distance):
    async def scenario():
        root = tmp_path / "retreat"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "危険から離れる。", []))
        child = MovingThreat(journal, species=name, distance=distance)

        async def launch(*_args, **_kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE", "REST"}))
        model = Trace()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        p = session.perception
        context = session.execution.cognition.context

        async def observation():
            await p.wait_through(child.emit("move"))

        try:
            await p.wait_through(child.seq)
            before = p.body_frame.percepts
            assert p.get("Threat").state.value == 1
            # Native reachability is still generalized, but ATTACK is not enabled
            # for this retreat-only liveness fixture. Do not invent a zero.
            assert body.channel.mob == (99 if distance <= 3 else None)
            assert p.get("HostileInReach").state.value is None
            assert not p.body_frame.walk.retreat_clearance
            assert not any(c.action_motive == "RETREAT" for c in context.presentable())
            # The current walking grant remains an ordinary option under risk.
            await until(lambda: session.execution.defers == 1)
            assert any(row != "DEFER" and row["skill"]["operation"] == "MOVE"
                       and row.get("action_motive") != "RETREAT" for row in model.prompts[0].values())
            assert not child.sent

            child.side = -1
            await observation()
            assert p.body_frame.percepts == before and p.body_frame.walk.retreat_clearance
            await until(lambda: session.execution.defers == 2)
            first = model.prompts[-1]
            assert first["A"]["skill"]["target"] == "step:2" and first["A"]["action_motive"] == "RETREAT"

            # A different token for the same direction is not a fresh decision.
            child.site = offer(child.seq + 1)
            for _ in range(20):
                await observation()
            assert len(model.prompts) == 2 and not child.sent

            # Genuine escape loss cannot fabricate a retreat; a materially
            # regained escape can be seen even with ordinary movement retained.
            child.side = 1
            await observation()
            assert not any(c.action_motive == "RETREAT" for c in context.presentable())
            assert len(model.prompts) == 2
            child.side = -1
            await observation()
            await until(lambda: session.execution.defers == 3)
            assert len(model.prompts) == 3 and not child.sent
            for _ in range(20):
                await observation()
            assert len(model.prompts) == 3
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


class WorkBody(MockWorldBody):
    """Explicit ordinary WorldBody rejection, then an independent stock change."""

    def __init__(self):
        super().__init__()
        self.handlers = {"CRAFT": str}
        self.logs = 1
        self.species = ()
        self.operations = []

    def publish(self):
        self.sequence += 1
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, self.sequence,
            (State("BodyHealth", 20), State("BodyHunger", 20), State("Stationary", 1),
             State("Threat", 0), State("HandReady", 1), State("NearbyReady", 1),
             State("Inventory", self.logs, "oak_log"), State("Inventory", 0, "oak_planks"),
             State("CraftReady", 1), State("CraftReady", 1, "oak_planks")), observed_entity_kinds=self.species,
        ))
        return self.sequence

    async def operate(self, operation, target, ref):
        self.operations.append((operation, target))
        return Receipt(ref, None, "REJECTED")  # No World effect or optimistic stock update.


def test_real_material_change_reopens_a_previously_excluded_recipe(tmp_path):
    async def scenario():
        root = tmp_path / "craft"
        create(root, "利用できる原木を加工する。", [])
        world, model = WorkBody(), WalkOnce()
        stop, worker, session = await started(root, model, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert events(session, "RUN_ENDED")[0]["reason"] == "REJECTED"
            assert not session.execution.cognition.context.presentable()

            for _ in range(20):
                await session.perception.wait_through(world.publish())
            assert len(model.decisions) == 1 and world.operations == [("CRAFT", "oak_planks")]

            # Its Skill and Target did not change. The actual input premise did.
            world.logs = 2
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 1)
            assert model.decisions[-1]["options"]["A"]["skill"]["target"] == "oak_planks"
            for _ in range(20):
                await session.perception.wait_through(world.publish())
            assert len(model.decisions) == 2 and world.operations == [("CRAFT", "oak_planks")]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())
