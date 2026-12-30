"""Definite subject MOVE preflight refusal can renew on live evidence, never a replay."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import MineflayerEntityFact, MineflayerObservation
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.decision import GATHER_GOAL, Skill, subject_move_witness
from relay_v02.observations import ObservedDrop, ObservedObjects
from relay_v02.plugins import MockBackend
from relay_v02.storage import prepare_world_classification
from relay_v02.walk import ApproachSubject, WalkDestination
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import configured


class MaterialModel(MockBackend):
    def __init__(self):
        self.offers = []
        self.choose = True
        self.offered_skills = []

    async def select(self, prompt, identifiers):
        menu = json.loads(prompt)["options"]
        offer = next(((k, v) for k, v in menu.items() if isinstance(v, dict)
                      and v["goal_id"] == GATHER_GOAL and v["skill"]["target"].startswith("subject:")), None)
        if offer is not None:
            skill = Skill(**offer[1]["skill"])
            self.offers.append(skill.target)
            self.offered_skills.append(skill)
        return offer[0] if offer and self.choose else identifiers[-1]


def test_same_incarnation_material_move_renews_after_definite_native_refusal(tmp_path, monkeypatch):
    async def scenario():
        root, journal, child, _ = configured(tmp_path, monkeypatch, "arrival", route_only=True)
        prepare_world_classification(root, "minecraft")
        spawn = child.inbox.get_nowait()
        child.inbox.get_nowait()
        child.inbox.put_nowait(spawn)
        ident, birth, z = 41, 1, 4
        receive = child.receive

        async def read():
            row = await receive()
            if not isinstance(row, MineflayerObservation):
                return row
            s = row.snapshot
            near = (MineflayerEntityFact(ident, "item", "other", abs(s.position.z - z),
                                        replace(s.position, z=z), born_seq=birth),)
            s = replace(s, food=20, inventory=(), hand_ready=True, nearby_entities=near,
                        nearby_entities_coverage=replace(s.nearby_entities_coverage, candidate_count=1),
                        observed_objects=ObservedObjects("minecraft:overworld", 1, (),
                                                        (ObservedDrop(ident, birth, "oak_log"),)))
            if s.footing and s.footing.walk and not s.footing.issued:
                dest = WalkDestination(row.seq, 0, 64, z, "nearby", "item", ApproachSubject(ident, birth), True)
                s = replace(s, footing=replace(s.footing, walk=replace(
                    s.footing.walk, destination=None, approaches=(dest,), route_only=True)))
            return replace(row, snapshot=s)

        monkeypatch.setattr(child, "receive", read)
        child.started.config = replace(child.started.config, gather="both")
        child.revoke_before = True

        def emit_grant():
            child.site = child.offer(child.seq + 1)
            child.emit("move")
            return child.seq

        emit_grant()
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"MOVE", "DIG", "ACQUIRE", "LOOK"}))
        model = MaterialModel()
        stop, task, session = await started(root, model, body, explore_regions=True)
        cap = session.execution.capability
        ctx = session.execution.cognition.context
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            first, = events(session, "RUN_ENDED")
            target = "subject:41:1"
            assert (first["outcome"], first["reason"], first["target"]) == (None, "STALE_TARGET", target)
            assert first["move_attempt"]["basis"][5] == target
            assert not ctx.presentable()
            assert not child.sent and not rows(journal.path)
            # Exactly the original subject, same position, new witnessed offer.
            await session.perception.wait_through(emit_grant())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            second = events(session, "RUN_ENDED")[-1]
            assert (second["outcome"], second["reason"]) == (None, "STALE_TARGET")
            assert model.offers == [target, target]
            assert first["move_attempt"]["basis"] == second["move_attempt"]["basis"]
            assert not child.sent and not rows(journal.path) and journal.ready()
            # Positive repeated frames/counter changes do not replenish identical refusals.
            for _ in range(20):
                await session.perception.wait_through(emit_grant())
            assert subject_move_witness(cap, target) is not None
            assert any(c.skill.target == target for c in cap.candidates(goal_limit=None))
            assert not any(c.skill.target == target for c in ctx.presentable())
            assert model.offers == [target, target]
            # A new observed cell for the same incarnation is materially different.
            model.choose = False
            z = 5
            await session.perception.wait_through(emit_grant())
            await until(lambda: len(model.offers) == 3)
            assert model.offers[-1] == target
            # Same ID reused with a different birth is not a requalification of the old subject.
            birth = child.seq + 1
            await session.perception.wait_through(emit_grant())
            await until(lambda: len(model.offers) == 4)
            assert model.offers[-1] != target
            negative = dict(second, outcome="UNKNOWN", reason="HOLD")
            # The actual fitted offer is the witness under test. A subsequent
            # DEFER may already have removed it from Context.presentable(),
            # while the Body's independent physical qualification remains.
            new_skill = model.offered_skills[-1]
            assert new_skill.target == model.offers[-1] != target
            assert any(c.skill == new_skill for c in cap.candidates(goal_limit=None))
            assert not ctx._preflight_requalified(negative, new_skill)
            assert not child.sent and not rows(journal.path) and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)
    asyncio.run(scenario())


@pytest.mark.parametrize("withdraw_offer", [True, False])
def test_automatic_parent_only_propagates_whole_episode_no_effect(tmp_path, withdraw_offer):
    from relay_v02.plugins import Receipt
    from relay_v02.storage import create
    from relay_v02.survival import HUNGER_GOAL
    from relay_v02.walk import WalkView
    from test_v02_hunt_automatic import HuntWorld

    class PigWorld(HuntWorld):
        def __init__(self):
            super().__init__("same", far=True)
            self.offered = True

        def publish(self, **kwargs):
            seq = super().publish(**kwargs)
            frame = self.frames.get_nowait()
            walk = WalkView("forward", route_only=True, approaches=(WalkDestination(
                seq, 0, 64, self.subject_z, "nearby", "pig", ApproachSubject(7, self.birth), True),))
            self.frames.put_nowait(replace(frame, walk=walk if self.offered else None,
                observed_objects=None))
            return seq

        async def operate(self, operation, target, ref):
            assert operation == "MOVE" and target == "subject:7:1"
            self.operations.append((operation, target))
            if withdraw_offer:
                self.offered = False
                seq = self.publish()
                await self.session.perception.wait_through(seq)
            return Receipt(ref, None, "STALE_TARGET")

    # The test Backend sees real fitted L1 and selects only its hunting MOVE.
    class Model(MockBackend):
        def __init__(self):
            self.calls = 0
        async def select(self, prompt, identifiers):
            menu = json.loads(prompt)["options"]
            offer = next((k for k,v in menu.items() if isinstance(v,dict)
                          and v["goal_id"] == HUNGER_GOAL and v["skill"]["target"]=="subject:7:1"),None)
            if offer is not None:
                self.calls += 1
                if self.calls == 1:
                    await gate.wait()
                return offer
            return identifiers[-1]

    async def scenario():
        nonlocal gate
        gate = asyncio.Event()
        root = tmp_path / "self"
        create(root, "食料を確保する。", [], world="minecraft")
        world, model = PigWorld(), Model()
        stop, task, session = await started(root, model, world)
        world.session = session
        gate.set()
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            parent = events(session, "RUN_ENDED")[-1]
            assert (parent["outcome"], parent["reason"]) == (None, "STALE_TARGET")
            assert parent["move_attempt"]["basis"][5] == "subject:7:1"
            world.offered = True
            await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 4)
            assert len(world.operations) == model.calls == 2
            world.offered = True
            for _ in range(20):
                await session.perception.wait_through(world.publish())
            assert len(world.operations) == model.calls == 2
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)
    gate = None
    asyncio.run(scenario())
