"""Same-subject AUTOMATIC hunts through the ordinary Runtime and Action evidence paths."""
import asyncio
from time import time_ns

import pytest

from relay_v02.classification_profiles import minecraft_food_profile
from relay_v02.perception import Frame, State
from relay_v02.plugins import ObservedReceipt, Receipt, TrackedMoveReceipt
from relay_v02.storage import create
from relay_v02.walk import ApproachArrival, ApproachSubject, WalkDestination, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Flat, Trace


class HuntWorld(Flat):
    def __init__(self, mode, *, far=False):
        super().__init__(look=False, hunger=10)
        self.handlers["ATTACK"] = None
        self.mode, self.far = mode, far
        self.target_ref = "7:1"
        self.birth = 1
        self.subject_z = 8
        self.cell = 0
        self.threat = 0
        self.hits = 0
        self.preflight_lost = False

    def publish(self, *, probe=None, arrival=None):
        self.sequence += 1
        step = self.sequence if self.far else None
        self.walk = WalkView("forward", destination=WalkDestination(
            step, 0, 64, self.subject_z, "nearby", "pig", ApproachSubject(7, self.birth)), route_only=True
        ) if self.far else None
        states = (
            State("BodyHealth", 20), State("BodyHunger", 10),
            *(State("Inventory", 0, item) for item in minecraft_food_profile()["edible"]),
            State("HandReady", 1), State("NearbyReady", 1), State("Threat", self.threat),
            State("Stationary", 1), State("PositionX", 0), State("PositionY", 64), State("PositionZ", self.cell),
            State("StepTarget", step), State("StepOpen", 1 if step else None), State("AtStep", 0 if step else None),
        )
        attack = (("pig", self.target_ref),) if not self.far and self.target_ref else ()
        self.frames.put_nowait(Frame(*self.identity, self.sequence, time_ns() // 1_000_000, states,
            native_probe=probe, observed_entity_kinds=("pig",) if self.target_ref else (),
            walk=self.walk, tracked_arrival=arrival, attack_offers=attack))
        return self.sequence

    async def operate(self, operation, target, ref):
        self.operations.append((operation, target))
        if operation == "MOVE":
            self.cell, self.far = 7, False
            arrival = ApproachArrival(7, self.birth, 0, 64, self.subject_z)
            seq = self.publish(probe=f"{ref.request_id}:part:0:next", arrival=(target, arrival))
            return TrackedMoveReceipt(ref, seq, "DESTINATION_ARRIVED", target,
                                      self.native_session, "SUCCESS", 1, arrival)
        assert operation == "ATTACK" and target == "7:1"
        if self.mode == "hold":
            return Receipt(ref, None, "HOLD")
        if self.mode == "preflight" and not self.preflight_lost:
            self.preflight_lost, self.far = True, True
            # A positive observation of the same animal in a new place,
            # before ATTACK has reserved or written anything.
            self.publish()
            await asyncio.sleep(0)
            return Receipt(ref, None, "STALE_TARGET")
        before = self.publish(probe=f"{ref.request_id}:before")
        self.sequence += 1
        ack = self.sequence
        self.hits += 1
        if self.mode == "replace":
            self.target_ref = f"7:{ack}"
        elif self.mode == "danger":
            self.threat = 1
        elif self.hits == 2 or self.mode == "lost":
            self.target_ref = None
        after = self.publish(probe=f"{ref.request_id}:after")
        return ObservedReceipt(ref, after, "OBSERVED_HIT", operation, target,
                               self.native_session, before, ack, None, "SUCCESS")


class OneSelection(Trace):
    async def select(self, prompt, identifiers):
        self.choose = self.choose if not self.prompts else None
        return await super().select(prompt, identifiers)


@pytest.mark.parametrize(("mode", "far", "hits"), [
    ("same", False, 2), ("same", True, 2), ("replace", False, 1),
    ("lost", False, 1), ("danger", False, 1),
])
def test_single_selection_same_subject_then_stops(tmp_path, mode, far, hits):
    async def case():
        root = tmp_path / "self"
        create(root, "食料を集める。", [], world="minecraft")
        body = HuntWorld(mode, far=far)
        model = OneSelection(choose="MOVE" if far else "ATTACK")
        stop, worker, session = await started(root, model, body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == hits + int(far) + 1)
            assert body.operations[-hits:] == [("ATTACK", "7:1")] * hits
            assert len(body.operations) == hits + int(far)
            ended = events(session, "RUN_ENDED")
            parent = next(row for row in ended if "parent_run_id" not in row)
            assert all(row["parent_run_id"] == parent["run_id"] for row in ended if row is not parent)
            assert parent["reason"] == "AUTOMATIC_SUBJECT_OR_MOTIVE_UNAVAILABLE" and parent["outcome"] is None
            assert sum(row["reason"] == "OBSERVED_HIT" for row in ended) == hits
            assert len(events(session, "SELECTED")) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())


class GateSelection(Trace):
    def __init__(self):
        super().__init__(choose="MOVE")
        self.enter = asyncio.Event()
        self.release = asyncio.Event()

    async def select(self, prompt, identifiers):
        selected = await super().select(prompt, identifiers)
        if len(self.prompts) == 1:
            self.enter.set()
            await self.release.wait()
        return selected


@pytest.mark.parametrize("same_heading", [True, False])
def test_fresh_frontier_grant_during_l1_rebinds_only_same_heading(tmp_path, same_heading):
    from test_v02_frontier_goal import FrontierWorld

    class Rotating(FrontierWorld):
        direction = 1.

        def _walk(self):
            return WalkView("forward", origin_xz=(0., self.z), direction_xz=(0., self.direction))

    async def case():
        root = tmp_path / "self"
        create(root, "探索する。", [])
        body, model = Rotating(), GateSelection()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await asyncio.wait_for(model.enter.wait(), 2)
            model.choose = None  # If intent is stale, subsequent fresh SELECT merely defers.
            original = body.source
            if not same_heading:
                body.direction = -1.
            await session.perception.wait_through(body.update())
            fresh = body.source
            assert original != fresh
            model.release.set()
            if same_heading:
                await until(lambda: bool(events(session, "RUN_ENDED")))
                assert body.operations == [("MOVE", f"frontier:{fresh}:16")]
            else:
                await until(lambda: session.execution.defers > 0)
                assert body.operations == []
        finally:
            model.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())


@pytest.mark.parametrize("far", [True, False])
def test_uncertain_child_ends_hunt_without_repeating_or_claiming_success(tmp_path, far):
    async def case():
        root = tmp_path / "self"
        create(root, "食料を集める。", [], world="minecraft")
        body, model = HuntWorld("hold", far=far), OneSelection(choose="MOVE" if far else "ATTACK")
        stop, worker, session = await started(root, model, body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 2 + int(far))
            ended = events(session, "RUN_ENDED")
            parent = next(row for row in ended if "parent_run_id" not in row)
            assert parent["outcome"] == "UNKNOWN" and parent["reason"] == "HOLD"
            assert len(body.operations) == 1 + int(far) and len(events(session, "SELECTED")) == 1
            assert not any(row["reason"] == "OBSERVED_HIT" for row in ended)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())


def test_request_stop_after_confirmed_hit_does_not_duplicate_hit_or_claim_uncertainty(tmp_path):
    async def case():
        root = tmp_path / "self"
        create(root, "食料を集める。", [], world="minecraft")
        body, model = HuntWorld("same"), OneSelection(choose="ATTACK")
        # Gate the actual action result before returning it to AUTOMATIC, in
        # order to simulate cooperative Run cancellation after settlement.
        model.enter = asyncio.Event()
        original = body.operate
        holder = {}

        async def operate(operation, target, ref):
            receipt = await original(operation, target, ref)
            session = holder["session"]
            await session.perception.wait_through(receipt.sequence)
            run, = session.execution.runs.values()
            run.cancel_requested = True
            return receipt

        body.operate = operate
        stop, worker, session = await started(root, model, body)
        holder["session"] = session
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            ended = events(session, "RUN_ENDED")
            parent = next(row for row in ended if "parent_run_id" not in row)
            assert parent["outcome"] is None and parent["reason"] == "AUTOMATIC_STOPPED"
            assert sum(row["reason"] == "OBSERVED_HIT" for row in ended) == 1
            assert body.operations == [("ATTACK", "7:1")]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())


@pytest.mark.parametrize("same_subject", [True, False])
def test_ordinary_approach_rebinds_new_location_not_new_incarnation(tmp_path, same_subject):
    async def case():
        root = tmp_path / "self"
        create(root, "探索する。", [])  # No Minecraft FoodSource seed: ordinary curiosity, not hunting.
        body, model = HuntWorld("same", far=True), GateSelection()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await asyncio.wait_for(model.enter.wait(), 2)
            assert any(row != "DEFER" and row["goal_id"] == "exploration:APPROACH_ENTITY:self"
                       for row in model.prompts[0].values())
            model.choose = None
            body.subject_z = 9
            if not same_subject:
                body.birth = body.sequence + 1
            await session.perception.wait_through(body.publish())
            fresh_target = body.walk.destination.target
            model.release.set()
            if same_subject:
                await until(lambda: bool(events(session, "RUN_ENDED")))
                assert body.operations == [("MOVE", fresh_target)]
            else:
                await until(lambda: session.execution.defers > 0)
                assert body.operations == []
        finally:
            model.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())

def test_unissued_hunt_hit_can_rebind_same_target_to_new_approach(tmp_path):
    async def case():
        root = tmp_path / "self"
        create(root, "食料を集める。", [], world="minecraft")
        body = HuntWorld("preflight")
        backend = OneSelection(choose="ATTACK")
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: not session.execution.runs and body.hits == 2)
            ended = events(session, "RUN_ENDED")
            parent = next(row for row in ended if "parent_run_id" not in row)
            children = [row for row in ended if row.get("parent_run_id") == parent["run_id"]]
            assert [row["reason"] for row in children] == [
                "STALE_TARGET", "DESTINATION_ARRIVED", "OBSERVED_HIT", "OBSERVED_HIT",
            ]
            assert len(events(session, "SELECTED")) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
