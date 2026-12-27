"""Generic motives bind current observed material, crop and inventory conditions."""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.decision import GATHER_GOAL, Capability, Schema, fixed_place_interest
from relay_v02.long_goal import LongGoalCondition, LongGoalProposal
from relay_v02.observations import ObservedBlock, ObservedGaze, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import ObservedReceipt
from relay_v02.storage import create
from relay_v02.walk import FrontierDirection, WalkDestination, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_choice_restoration import Backend, Body

LEVEL = "minecraft:overworld"
ITEM = "cobblestone"
REF = "dig:" + "a" * 32
TARGET = "withdraw:1:1:1:1:1:2:4:" + ITEM


def test_gather_neutral_purpose_accepts_new_observed_material():
    p = Perception("self", "session")
    cap = Capability(p, None)
    cap.operations = {"DIG"}
    schema = Schema(cap.replace)
    p.subscribe_frames(schema.observe_surroundings)
    facts = (State("BodyHealth", 20), State("HandReady", 1), State("NearbyReady", 1))
    frame = Frame("self", "session", 1, 1, facts,
                  observed_objects=ObservedObjects(LEVEL, 1, (ObservedBlock(1, 64, 0, "red_sandstone"),), ()),
                  gather_offers=(("DIG", REF),), gather_kinds=((REF, "red_sandstone"),))
    assert p.receive(frame)
    candidate, = cap.candidates()
    assert candidate.goal_id == GATHER_GOAL == "materials:COLLECT:self"
    assert candidate.skill.target == REF and candidate.observed_target_kind == "red_sandstone"
    assert "oak" not in candidate.goal_id
    assert p.receive(replace(frame, sequence=2, gather_offers=(), gather_kinds=()))
    assert not list(cap.candidates())


@pytest.mark.parametrize("focused", (False, True))
def test_generic_fixed_block_requires_positive_inspection_or_exploration(focused):
    p = Perception("self", "session")
    block = ObservedBlock(0, 64, 0, "red_sandstone")
    place = WalkDestination(1, *block.key[:3], "nearby", block.block)
    frame = Frame("self", "session", 1, 1, (State("BodyHealth", 20), State("StepTarget", 1),
                                             State("StepOpen", 1), State("AtStep", 0), State("NearbyReady", 1)),
                  observed_objects=ObservedObjects(LEVEL, 1, (block,), (),
                                                   gaze=ObservedGaze("front", block) if focused else None),
                  walk=WalkView("forward", origin_xz=(0., 0.), direction_xz=(0., -1.), destination=place,
                                frontiers=(FrontierDirection("forward", (0., -1.)),), frontiers_checked=True))
    # Pure scope/current-view helper: not every observed uninteresting ground
    # should turn into an inspection motive simply due to its physical grant.
    assert p.receive(frame)
    assert fixed_place_interest(p, place) is focused


class StockBody(Body):
    native_session = "generic-stock-cpu"

    def __init__(self, owned):
        super().__init__(("WITHDRAW",))
        self.owned, self.stock, self.offer = owned, 4, False

    def states(self):
        states = (*super().states(), State("Inventory", self.stock, ITEM),
                  State("MenuStock", self.stock, ITEM), State("MenuStock", 1, "extended"))
        if self.owned:
            states += (State("MenuOwned", 1),)
        return states + ((State("MenuOffer", 1, TARGET),) if self.offer else ())

    async def operate(self, operation, target, ref):
        assert (operation, target) == ("WITHDRAW", TARGET)
        self.writes.append((operation, target))
        before = await self._probe(ref, "before")
        ack = await self._probe(ref, None)
        self.stock += 4
        self.offer = False
        after = await self._probe(ref, "after:0", proof=f"{ref.request_id}:after|{target}")
        return ObservedReceipt(ref, after, "OBSERVED_WITHDRAWAL", operation, target,
                               self.native_session, before, ack, None, "SUCCESS")

    async def _probe(self, ref, suffix, proof=None):
        self.sequence += 1
        row = Frame(*self.identity, self.sequence, self.sequence,
                    self.states() + ((State("MenuProof", 1, proof),) if proof else ()),
                    native_probe=f"{ref.request_id}:{suffix}" if suffix else None)
        self.frames.put_nowait(row)
        return row.sequence


@pytest.mark.parametrize("owned", (False, True))
def test_long_goal_uses_exact_owned_withdrawal_when_nonzero_stock(tmp_path, owned):
    async def run():
        root = tmp_path / "self"
        create(root, "材料が必要なときだけ確かめて集めたい。", [])
        body, backend = StockBody(owned), Backend("WITHDRAW" if owned else "DEFER")
        stop, worker, session = await started(root, backend, body)
        cap = session.execution.capability
        try:
            scope = cap.long_goal_scope()
            assert cap.long_goals.accept(LongGoalProposal("材料を備える",
                                    (LongGoalCondition("inventory", ITEM, 8),)), scope)
            body.offer = True
            await session.perception.wait_through(body.publish())
            if owned:
                await until(lambda: len(events(session, "RUN_ENDED")) == 1)
                assert body.writes == [("WITHDRAW", TARGET)] and body.stock == 8
                assert cap.long_goals.view()[0]["state"] == "COMPLETED"
                assert events(session, "RUN_ENDED")[0]["outcome"] == "SUCCESS"
            else:
                await asyncio.sleep(.04)
                assert not body.writes and not cap.menu_targets("WITHDRAW")
                assert cap.long_goals.view()[0]["state"] == "ACTIVE"
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())

@pytest.mark.parametrize("owned", (False, True))
def test_ordinary_menu_goal_uses_current_observed_unlearned_material(tmp_path, owned):
    async def run():
        root = tmp_path / "self"
        create(root, "観測した資材を必要なときに備えたい。", [])
        body, backend = StockBody(owned), Backend("WITHDRAW" if owned else "DEFER")
        body.stock, body.offer = 0, True
        stop, worker, session = await started(root, backend, body)
        cap = session.execution.capability
        try:
            assert ITEM not in cap.classified("Material")
            assert ITEM in cap.current_material_items()
            if owned:
                await until(lambda: len(events(session, "RUN_ENDED")) == 1)
                assert body.writes == [("WITHDRAW", TARGET)] and body.stock == 4
                assert events(session, "RUN_ENDED")[0]["outcome"] == "SUCCESS"
            else:
                await asyncio.sleep(.04)
                assert not body.writes and not cap.menu_targets("WITHDRAW")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
