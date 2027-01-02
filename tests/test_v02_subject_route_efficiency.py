"""Recognition does not substitute for a subject-specific first MOVE grant."""
import asyncio
import json
from dataclasses import replace
from hashlib import sha256

import pytest

from relay_v02.storage import create
from relay_v02.walk import ApproachSubject, WalkDestination, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_c_walk_runtime import Trace
from test_v02_choice_restoration import ordinary_context_fit
from test_v02_hunt_automatic import HuntWorld


class Subjects(HuntWorld):
    supports_frontier_move = True

    def __init__(self):
        super().__init__("same", far=True)
        self.qualified = ()
        self.target_offset = 0
        self.route_revision = {}

    def route_key(self, ident):
        return sha256(f"{ident}:{self.route_revision.get(ident, 0)}".encode()).hexdigest()

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        frame = self.frames.get_nowait()
        # Recognition remains present even when none of the independently
        # recognized subjects has a current first-leg movement proof.
        approaches = tuple(
            WalkDestination(seq, ident % 5, 64, 8 + self.target_offset + ident % 3,
                            "nearby", "salmon", ApproachSubject(ident, 1), True, route_key=self.route_key(ident))
            for ident in self.qualified
        )
        walk = WalkView("forward", origin_xz=(0., float(self.cell)), direction_xz=(0., 1.),
                        approaches=approaches)
        self.frames.put_nowait(replace(frame, walk=walk, observed_entity_kinds=("salmon",)))
        return seq


def test_recognized_subjects_without_route_leave_ordinary_exploration_alive(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "食料を探して周囲を探索する。", [], world="minecraft")
        world, model = Subjects(), Trace()
        stop, worker, session = await started(root, model, world, explore_regions=True)
        try:
            await until(lambda: session.execution.defers >= 1)
            cap, ctx = session.execution.capability, session.execution.cognition.context
            assert "salmon" in session.perception.body_frame.observed_entity_kinds
            assert not any(c.approach for c in cap.candidates(goal_limit=None))
            assert any(c.frontier for c in ordinary_context_fit(ctx))
            for n in range(20):
                world.target_offset = n
                await session.perception.wait_through(world.publish())
            assert not any(c.approach for c in ordinary_context_fit(ctx))
            assert any(c.frontier for c in ordinary_context_fit(ctx))
            count = len(model.prompts)
            # Only an independently admitted route restores the candidate.
            world.qualified = (7,)
            world.target_offset = 0
            await session.perception.wait_through(world.publish())
            await until(lambda: len(model.prompts) > count)
            assert any(c.skill.target == "subject:7:1" for c in ordinary_context_fit(ctx))
            assert any(row != "DEFER" and row["skill"]["target"] == "subject:7:1"
                       for row in model.prompts[-1].values())
            assert not world.operations  # model deferred; no invented controls
            before = len(model.prompts)
            world.qualified = ()
            await session.perception.wait_through(world.publish())
            assert not any(c.approach for c in ordinary_context_fit(ctx))
            world.qualified = (7,)
            await session.perception.wait_through(world.publish())
            await until(lambda: len(model.prompts) > before)
            assert not world.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


class SelectSubject(Trace):
    """Choose a currently offered tracked subject, irrespective of its ID."""
    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.prompts.append(options)
        return next((key for key, row in options.items()
                     if row != "DEFER" and row["skill"]["target"].startswith("subject:")),
                    identifiers[-1])


def test_unconfirmed_writer_hold_is_not_retired_as_definite_route_refusal(tmp_path):
    from relay_v02.plugins import Receipt
    from test_v02_b1_stop import events

    class Held(Subjects):
        physical_authority_held = False

        async def operate(self, operation, target, ref):
            self.operations.append((operation, target))
            self.physical_authority_held = True
            return Receipt(ref, None, "HOLD")

    async def scenario():
        root = tmp_path / "self"
        create(root, "食料を探して周囲を探索する。", [], world="minecraft")
        world, model = Held(), SelectSubject()
        world.qualified = (7, 8)
        stop, worker, session = await started(root, model, world, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            ended = events(session, "RUN_ENDED")
            assert all((row["outcome"], row["reason"]) == ("UNKNOWN", "HOLD") for row in ended)
            for n in range(20):
                world.target_offset = n % 5
                world.qualified = tuple(range(7, 20))
                await session.perception.wait_through(world.publish())
            assert len(world.operations) == 1
            assert not any(c.skill.operation == "MOVE" for c in ordinary_context_fit(session.execution.cognition.context))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())



@pytest.mark.parametrize("reason", ["ROUTE_UNCONFIRMED", "SUBJECT_OBSERVATION_MISSING"])
def test_definite_first_route_refusal_stays_closed_for_13_subjects_until_new_proof(tmp_path, reason):
    from relay_v02.plugins import MoveRouteRefusal
    from test_v02_b1_stop import events

    class Refused(Subjects):
        async def operate(self, operation, target, ref):
            assert operation == "MOVE" and target.startswith("subject:")
            self.operations.append((operation, target))
            return MoveRouteRefusal(ref, None, reason,
                                    route_key=self.route_key(int(target.split(":")[1])))

    async def scenario():
        root = tmp_path / "self"
        create(root, "食料を探して周囲を探索する。", [], world="minecraft")
        world, model = Refused(), SelectSubject()
        stop, worker, session = await started(root, model, world, explore_regions=True)
        ctx = session.execution.cognition.context
        try:
            await until(lambda: session.execution.defers >= 1)
            # Interleave 13 distinct observed incarnations, each crossing the
            # positive route offer -> START definitely not applied boundary.
            for ident in range(7, 20):
                count = len(world.operations)
                world.qualified = (ident,)
                await session.perception.wait_through(world.publish())
                await until(lambda: len(events(session, "RUN_ENDED")) >= 2 * (count + 1))
                assert world.operations[-1] == ("MOVE", f"subject:{ident}:1")
            assert len(world.operations) == 13
            assert all(row["outcome"] is None and row["reason"] == reason
                       for row in events(session, "RUN_ENDED"))

            # Latest prompt history is much shorter than this interleaving;
            # subject positions and native observation seq change repeatedly.
            # Positive unchanged route proof isn't a new material premise.
            world.qualified = tuple(range(7, 20))
            for n in range(100):
                world.target_offset = n % 8
                await session.perception.wait_through(world.publish())
                assert not any(c.approach for c in ordinary_context_fit(ctx))
            assert len(world.operations) == 13
            assert any(c.frontier for c in ordinary_context_fit(ctx))

            # A different Body-attested first edge revives precisely the
            # subject with new proof, not all targets and not a permanent ban.
            world.route_revision[7] = 1
            await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) >= 28)
            assert world.operations[-1] == ("MOVE", "subject:7:1")
            assert len(world.operations) == 14
            for _ in range(16):
                await session.perception.wait_through(world.publish())
            assert not any(c.approach for c in ordinary_context_fit(ctx))
            assert len(world.operations) == 14
            # Returning to an earlier refused basis is not new evidence.
            world.route_revision[7] = 0
            await session.perception.wait_through(world.publish())
            assert not any(c.approach for c in ordinary_context_fit(ctx))
            assert len(world.operations) == 14
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_same_route_subject_reacquires_only_after_complete_observed_absence(tmp_path):
    from relay_v02.perception import NearbySubject
    from relay_v02.plugins import MoveRouteRefusal
    from test_v02_b1_stop import events

    class Scoped(Subjects):
        sample = "present"
        def publish(self, **kwargs):
            seq = super().publish(**kwargs)
            frame = self.frames.get_nowait()
            rows = (NearbySubject(7, None if self.sample=="unknown-birth" else 1, "salmon", (0.,0.,8.), False),) if self.sample in ("present", "unknown-birth") else ()
            self.frames.put_nowait(replace(frame, nearby_subjects=rows, nearby_subjects_complete=self.sample != "partial",
                nearby_subjects_range=16, subject_origin=(0.,64.,float(self.cell)), subject_scope=("minecraft:overworld",1)))
            return seq
        async def operate(self, operation, target, ref):
            self.operations.append((operation,target))
            return MoveRouteRefusal(ref,None,"SUBJECT_OBSERVATION_MISSING",route_key=self.route_key(7))

    async def scenario():
        root=tmp_path/"self"
        create(root,"食料を探して周囲を探索する。",[],world="minecraft")
        world,model=Scoped(),SelectSubject()
        stop,worker,session=await started(root,model,world,explore_regions=True)
        ctx=session.execution.cognition.context
        try:
            await until(lambda:session.execution.defers>=1)
            world.qualified=(7,)
            await session.perception.wait_through(world.publish())
            await until(lambda:len(events(session,"RUN_ENDED"))>=2)
            for status in ("partial","unknown-birth"):
                world.qualified=()
                world.sample=status
                await session.perception.wait_through(world.publish())
                world.qualified=(7,)
                world.sample="present"
                await session.perception.wait_through(world.publish())
                assert not any(c.approach for c in ordinary_context_fit(ctx))
            assert len(world.operations)==1
            world.qualified=()
            world.sample="absent"
            await session.perception.wait_through(world.publish())
            world.qualified=(7,)
            world.sample="present"
            await session.perception.wait_through(world.publish())
            await until(lambda:len(events(session,"RUN_ENDED"))>=4)
            assert len(world.operations)==2
            for _ in range(10):
                await session.perception.wait_through(world.publish())
            assert len(world.operations)==2
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


@pytest.mark.parametrize("reason,can_requalify", [("ROUTE_UNCONFIRMED", True), ("ROUTE_UNKNOWN", True),
                                             ("SUBJECT_OBSERVATION_MISSING", False), ("ROUTE_BLOCKED", False)])
def test_current_positive_subject_route_requires_relevant_loss_then_requalification(tmp_path, reason, can_requalify):
    from relay_v02.perception import NearbySubject
    from relay_v02.plugins import MoveRouteRefusal
    from relay_v02.walk import FrontierDirection
    from test_v02_b1_stop import events

    class Refused(Subjects):
        observed = 10_000
        complete = True

        def publish(self, **kwargs):
            seq = super().publish(**kwargs)
            frame = self.frames.get_nowait()
            walk = replace(frame.walk, frontiers_checked=True,
                           frontiers=(FrontierDirection("forward", (0., 1.)),))
            subjects = (NearbySubject(7, 1, "salmon", (0.,0.,8.), False),)
            self.frames.put_nowait(replace(frame, walk=walk, observed_at=self.observed,
                nearby_subjects=subjects, nearby_subjects_complete=self.complete, nearby_subjects_range=16,
                subject_origin=(0.,64.,float(self.cell)), subject_scope=("minecraft:overworld",1)))
            return seq

        async def operate(self, operation, target, ref):
            self.operations.append((operation, target))
            return MoveRouteRefusal(ref, None, reason,
                                    route_key=self.route_key(int(target.split(":")[1])))

    async def scenario():
        root = tmp_path / "self"
        create(root, "食料を探して周囲を探索する。", [], world="minecraft")
        world, model = Refused(), SelectSubject()
        stop, worker, session = await started(root, model, world, explore_regions=True)
        ctx = session.execution.cognition.context
        try:
            await until(lambda: session.execution.defers >= 1)
            world.qualified = (7,)
            await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert len(world.operations) == 1
            assert not any(c.approach for c in ordinary_context_fit(ctx))
            for n in range(20):
                world.observed = 10_001 + n
                await session.perception.wait_through(world.publish())
            for at in (70_100,500_000,1_000_000):
                world.observed = at
                await session.perception.wait_through(world.publish())
                assert not any(c.approach for c in ordinary_context_fit(ctx))
            assert len(world.operations) == 1
            # Partial absence cannot attest a changed route qualification.
            world.complete, world.qualified = False, ()
            await session.perception.wait_through(world.publish())
            world.complete, world.qualified = True, (7,)
            await session.perception.wait_through(world.publish())
            assert not any(c.approach for c in ordinary_context_fit(ctx))
            assert len(world.operations) == 1
            # A complete current assessment still observes the subject but
            # has lost its route. Only its subsequent new positive proof can
            # discharge the previous information wait.
            world.qualified = ()
            await session.perception.wait_through(world.publish())
            world.qualified = (7,)
            await session.perception.wait_through(world.publish())
            if can_requalify:
                await until(lambda: len(events(session, "RUN_ENDED")) >= 4)
            else:
                await asyncio.sleep(.025)
            expected = 2 if can_requalify else 1
            assert len(world.operations) == expected
            for _ in range(15):
                await session.perception.wait_through(world.publish())
                assert not any(c.approach for c in ordinary_context_fit(ctx))
            assert len(world.operations) == expected
            assert all(row["outcome"] is None for row in events(session, "RUN_ENDED"))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
