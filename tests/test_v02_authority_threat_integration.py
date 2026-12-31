"""CPU-only integration of temporary Body admission and ordinary survival choices."""

import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.decision import COMBAT_GOAL, THREAT_GOAL
from relay_v02.perception import State
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from relay_v02.walk import WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Flat, Trace


class SurvivalBody(Flat):
    def __init__(self, health=8, clearance=True, threat=True, reach=True, held=False):
        super().__init__(walk=WalkView("forward", origin_xz=(0, 0),
                                     direction_xz=(0, -1), retreat_clearance=clearance),
                         look=False)
        self.handlers["ATTACK"] = str
        self.health = health
        self.threat = threat
        self.reach = reach
        self.physical_authority_held = held

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        frame = self.frames.get_nowait()
        facts = tuple(s for s in frame.percepts if s.type != "BodyHealth") + (
            State("BodyHealth", self.health), State("Threat", int(self.threat)),
            State("HostileInReach", int(self.reach)),
            State("HostileEntity", 7 if self.reach else None),
            State("HostileSeenSince", 1 if self.reach else None),
        )
        self.frames.put_nowait(replace(frame, percepts=facts))
        return seq

    async def operate(self, operation, target, ref):
        assert not self.physical_authority_held
        self.operations.append((operation, target))
        return Receipt(ref, None, "EFFECT_AUTHORITY_RELEASED")

    async def operate_retreat(self, target, ref, still_current):
        assert still_current()
        return await self.operate("MOVE", target, ref)


class ScoreSelection(Trace):
    """One selection by ordinary menu score; no fabricated action."""
    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.prompts.append(options)
        if len(self.prompts) > 1:
            return identifiers[-1]
        return max((k for k in identifiers if options[k] != "DEFER"),
                   key=lambda k: options[k]["score"])


@pytest.mark.parametrize("health,clearance,reach,expected", [
    (8, True, True, ("MOVE", "ATTACK")),
    (20, True, True, ("ATTACK", "MOVE")),
    (3, False, True, ("ATTACK",)),
    (20, True, False, ("MOVE",)),
])
def test_threat_keeps_independent_legal_attack_and_retreat(tmp_path, health, clearance, reach, expected):
    async def scenario():
        root = tmp_path / "self"
        create(root, "自分を守りたい。", [])
        world = SurvivalBody(health, clearance, reach=reach)
        model = ScoreSelection()
        stop, worker, session = await started(root, model, world)
        try:
            await until(lambda: bool(model.prompts) and bool(events(session, "RUN_ENDED")))
            actual = [r for r in model.prompts[0].values() if r != "DEFER"]
            defense = [r for r in actual if r["goal_id"] in (THREAT_GOAL, COMBAT_GOAL)]
            assert set(r["skill"]["skill_id"] for r in defense) == set(expected)
            assert all(r["goal_id"] == (COMBAT_GOAL if r["skill"]["skill_id"] == "ATTACK" else THREAT_GOAL) for r in defense)
            if clearance and reach and health < 20:
                retreat = next(r for r in defense if r["skill"]["skill_id"] == "MOVE")
                attack = next(r for r in defense if r["skill"]["skill_id"] == "ATTACK")
                assert retreat["action_motive"] == "RETREAT"
                assert retreat["score"] > attack["score"]
            if not clearance:
                assert 0 < defense[0]["score"] <= 1.0
            assert sum(r["skill"]["skill_id"] == "ATTACK" for r in defense) == int(reach)
            terminal = events(session, "RUN_ENDED")[0]
            assert (terminal["outcome"], terminal["reason"]) == ("UNKNOWN", "EFFECT_AUTHORITY_RELEASED")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_actual_held_body_is_not_repeated_individual_failed_skill(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "危険から離れたい。", [])
        world = SurvivalBody(held=True)
        model = Trace()
        stop, worker, session = await started(root, model, world)
        try:
            for _ in range(10):
                sequence = world.publish()
            await session.perception.wait_through(sequence)
            assert not model.prompts and not world.operations
            assert THREAT_GOAL in session.execution.capability.goals
            assert not session.execution.cognition.context.presentable()
            await asyncio.sleep(0.02)  # drain the initial unchanged observations
            world.physical_authority_held = False
            # A fresh observation after certified Body release can expose
            # previously blocked choices even with the same physical facts.
            await session.perception.wait_through(world.publish())
            await until(lambda: bool(model.prompts))
            await asyncio.sleep(0.02)
            assert len(model.prompts) == 1 and not world.operations
            for _ in range(10):
                sequence = world.publish()
            await session.perception.wait_through(sequence)
            assert len(model.prompts) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
