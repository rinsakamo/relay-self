"""Ordinary Runtime continuous retreat over separate, settled MOVE grants."""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, NearbySubject, State
from relay_v02.plugins import FrontierMoveReceipt, Receipt
from relay_v02.storage import create
from relay_v02.walk import FrontierDirection, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_hunt_automatic import OneSelection
from test_v02_subjective_danger import RiskBody


class Pursuit(RiskBody):
    def __init__(self, case):
        super().__init__()
        self.case = case
        self.x = self.z = 0
        self.health = 20
        self.arrival = None
        self.clear = False
        self.unknown = False
        self.second_danger = False
        self.in_water = False
        self.physical_authority_held = False
        self.new_lane()

    def new_lane(self):
        lanes = (FrontierDirection("left", (-1., 0.)),)
        if self.case == "closing_alternate" and self.operations:
            lanes += (FrontierDirection("forward", (0., -1.)),)
        self.walk = WalkView("left", origin_xz=(float(self.x), float(self.z)),
            direction_xz=(-1., 0.), frontiers=lanes, frontiers_checked=True)

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        f = self.frames.get_nowait()
        self.frames.put_nowait(replace(f, percepts=(*(r for r in f.percepts if r.type != "BodyHealth"),
            State("BodyHealth", self.health),
            State("PositionX", self.x), State("PositionY", 64), State("PositionZ", self.z),
            State("BodyInWater", int(self.in_water))),
            nearby_subjects=() if self.clear or self.unknown else (
                *((self.skeleton,) if not (self.case == "closing_occluded" and self.second_danger) else ()),
                *(
                (NearbySubject(18, 1, "fixture", ({
                    "new_conflicting": -2., "new_nearest_safe": 2., "closing_occluded": 2.,
                }.get(self.case, -15.), 0., 0.), True),) if self.second_danger else ())),
            nearby_subjects_complete=not (self.unknown or (self.case == "closing_occluded" and self.second_danger)),
            subject_scope=("minecraft:overworld", 1),
            subject_origin=(float(self.x),64.,float(self.z)), frontier_arrival=self.arrival,
            observed_objects=ObservedObjects("minecraft:overworld", 1,
                (ObservedBlock(1,64,2,"chest"),), ())))
        return seq

    async def operate_retreat(self, target, ref, still_current):
        assert still_current()
        self.operations.append(("MOVE", target))
        if self.case == "hold":
            self.physical_authority_held = True
            return Receipt(ref, None, "HOLD")
        if self.case != "false_arrival":
            if ":forward:16" in target:
                self.z -= 16
            else:
                self.x -= 16
        if self.case in ("closing_no_alt", "closing_alternate", "closing_new_actor", "closing_occluded") and len(self.operations) == 1:
            # Enemy gets closer despite the player's real arrival; HP
            # remains intact. Left still exists, but a new forward lane
            # can be chosen if proven on the next ordinary sample.
            self.skeleton = replace(self.skeleton, relative_position=(2.,0.,1.))
        elif self.case == "deteriorated":
            self.health = 15
            self.skeleton = replace(self.skeleton, relative_position=(2.,0.,0.))
        elif self.case == "hurt_but_gain":
            self.health = 15
            self.skeleton = replace(self.skeleton, relative_position=(14.,0.,0.))
        self.walk = self.source = None
        self.arrival = target, (float(self.x),64.,float(self.z))
        seq = self.publish(probe=f"{ref.request_id}:part:0:next")
        await self.session.perception.wait_through(seq)
        self.arrival = None
        if self.case == "wait":
            return FrontierMoveReceipt(ref, seq, "DESTINATION_ARRIVED", target,
                self.native_session, outcome="SUCCESS", segments=1, forward=16., horizontal_distance=16.)
        if len(self.operations) >= 2 or self.case == "clear":
            self.clear = True
        elif self.case in ("replacement", "closing_new_actor"):
            self.skeleton = replace(self.skeleton, born_seq=self.sequence + 1)
        elif self.case == "unknown":
            self.unknown = True
        elif self.case in ("new_danger", "new_conflicting", "new_nearest_safe", "closing_occluded"):
            self.second_danger = True
        elif self.case == "water":
            self.in_water = True
        if self.case != "blocked":
            self.new_lane()
            self.source = self.sequence + 1
        self.publish()
        return FrontierMoveReceipt(ref, seq, "DESTINATION_ARRIVED", target,
            self.native_session, outcome="SUCCESS", segments=1, forward=16.,
            horizontal_distance=16.)


@pytest.mark.parametrize("case,count,reason", [
    ("continuous", 2, "AUTOMATIC_ESCAPE_CLEAR"),
    ("clear", 1, "AUTOMATIC_ESCAPE_CLEAR"),
    ("blocked", 1, "AUTOMATIC_ESCAPE_NO_ROUTE"),
    ("unknown", 1, "AUTOMATIC_ESCAPE_CONTEXT_CHANGED"),
    ("replacement", 2, "AUTOMATIC_ESCAPE_CLEAR"),
    ("new_danger", 2, "AUTOMATIC_ESCAPE_CLEAR"),
    ("new_conflicting", 1, "AUTOMATIC_ESCAPE_NO_ROUTE"),
    ("new_nearest_safe", 2, "AUTOMATIC_ESCAPE_CLEAR"),
    ("closing_new_actor", 2, "AUTOMATIC_ESCAPE_CLEAR"),
    ("closing_occluded", 1, "AUTOMATIC_REAPPRAISAL"),
    ("closing_no_alt", 1, "AUTOMATIC_REAPPRAISAL"),
    ("closing_alternate", 2, "AUTOMATIC_ESCAPE_CLEAR"),
    ("water", 1, "AUTOMATIC_ESCAPE_CONTEXT_CHANGED"),
    ("false_arrival", 1, "AUTOMATIC_CHILD_ENDED"),
    ("hold", 1, "HOLD"),
    ("deteriorated", 1, "AUTOMATIC_REAPPRAISAL"),
    ("hurt_but_gain", 2, "AUTOMATIC_ESCAPE_CLEAR"),
])
def test_escape_one_selection_fresh_qualified_segments(tmp_path, case, count, reason):
    async def scenario():
        root=tmp_path/"self"
        create(root,"危険から離れたい。",[])
        body, model = Pursuit(case), OneSelection(choose="MOVE")
        stop, worker, session = await started(root,model,body,explore_regions=False)
        body.session = session
        try:
            await until(lambda: any("automatic_escape_scope" in r
                                    for r in events(session, "RUN_ENDED")))
            rows = events(session, "RUN_ENDED")
            parent, = [r for r in rows if "automatic_escape_scope" in r]
            children = [r for r in rows if r.get("parent_run_id") == parent["run_id"]]
            assert len(body.operations) == len(children) == count
            assert len({c["request_id"] for c in children}) == count
            assert parent["reason"] == reason
            assert parent["outcome"] == ("UNKNOWN" if case in {"hold", "false_arrival"} else None)
            if case not in {"hold", "false_arrival"}:
                assert all(c["reason"] == "DESTINATION_ARRIVED" for c in children)
            if case == "false_arrival":
                assert children[0]["outcome"] == "UNKNOWN"
            if case.startswith("closing_"):
                observed = children[0]["retreat_observation"]
                assert observed["before"]["health"] == observed["after"]["health"] == 20
                assert observed["after"]["distance"] < observed["before"]["distance"]
                if case == "closing_alternate":
                    assert ":left:16" in body.operations[0][1]
                    assert ":forward:16" in body.operations[1][1]
            if case in ("replacement", "closing_new_actor"):
                assert children[0]["retreat_observation"]["subject"][1] == 1
                assert children[1]["retreat_observation"]["subject"][1] != 1
            if case == "new_nearest_safe":
                assert children[0]["retreat_observation"]["subject"][0] == 17
                assert children[1]["retreat_observation"]["subject"][0] == 18
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


@pytest.mark.parametrize("interruption", ["stop", "body_died"])
def test_escape_releases_parent_without_dispatching_while_waiting_for_fresh_body(tmp_path, interruption):
    async def scenario():
        root = tmp_path / "self"
        create(root, "危険から離れたい。", [])
        body, model = Pursuit("wait"), OneSelection(choose="MOVE")
        stop, worker, session = await started(root, model, body, explore_regions=False)
        body.session = session
        try:
            await until(lambda: any(r.get("parent_run_id") and r["reason"] == "DESTINATION_ARRIVED"
                                    for r in events(session, "RUN_ENDED")))
            assert len(body.operations) == 1 and session.execution.runs
            if interruption == "body_died":
                body.sequence += 1
                seq = body.sequence
                body.frames.put_nowait(Frame(*body.identity, seq, 1, (State("BodyHealth", 0),),
                                         body_change="DIED"))
                await session.perception.wait_through(seq)
                await until(lambda: not session.execution.runs)
                assert not session.perception.body_available
            else:
                stop.set()
                await asyncio.wait_for(worker, 1)
            ended = events(session, "RUN_ENDED")
            parents = [r for r in ended if "automatic_escape_scope" in r]
            assert len(parents) == 1 and parents[0]["reason"] != "AUTOMATIC_ESCAPE_CLEAR"
            assert len(body.operations) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


@pytest.mark.parametrize("change,reads,moves", [
    ("unknown", 1, 1), ("blocked", 0, 0), ("nonstationary", 0, 0),
    ("replacement", 0, 0), ("refused", 1, 0),
])
def test_escape_admission_requalifies_only_current_read_only_route(tmp_path, change, reads, moves):
    from relay_v02.walk import MoveIntentDirection, frontier_target

    class Delayed(OneSelection):
        def __init__(self):
            super().__init__(choose="MOVE")
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def select(self, prompt, identifiers):
            choice = await super().select(prompt, identifiers)
            if len(self.prompts) == 1:
                assert self.prompts[0][choice]["action_motive"] == "RETREAT"
                self.started.set()
                await self.release.wait()
            return choice

    class ChangingBody(Pursuit):
        lost = False
        reads = 0

        def publish(self, **kwargs):
            seq = super().publish(**kwargs)
            if self.lost and self.walk is None and self.arrival is None:
                f = self.frames.get_nowait()
                row = MoveIntentDirection("left", (-1.,0.),
                    "BLOCKED" if change == "blocked" else "UNKNOWN",
                    "SUPPORT" if change == "blocked" else "TERRAIN_UNKNOWN", "a"*64)
                self.frames.put_nowait(replace(f, move_intent_directions=() if change == "nonstationary" else (row,),
                    percepts=tuple(replace(r, value=0) if change == "nonstationary" and
                                    r.type == "Stationary" else r for r in f.percepts)))
            return seq

        async def resolve_move_intent(self, target, ref):
            self.reads += 1
            assert self.reads == 1 and target.startswith("intent:")
            if change == "refused":
                return Receipt(ref, None, "MOVE_INTENT_TERRAIN_UNKNOWN")
            self.lost = False
            self.new_lane()
            seq = self.offer(self.walk)
            await self.session.perception.wait_through(seq)
            return frontier_target(seq, "left")

    async def scenario():
        root = tmp_path / "self"
        create(root, "危険から離れたい。", [])
        body, model = ChangingBody("clear"), Delayed()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        body.session = session
        try:
            await asyncio.wait_for(model.started.wait(), 2)
            body.lost = True
            if change == "replacement":
                body.skeleton = replace(body.skeleton, born_seq=body.sequence + 1)
            await asyncio.wait_for(session.perception.wait_through(body.offer(None)),2)
            model.release.set()
            if reads:
                await until(lambda: any("automatic_escape_scope" in r for r in events(session,"RUN_ENDED")))
            else:
                # A newly eligible alternative/changed body state may ask
                # another ordinary L1, which this model explicitly defers.
                for _ in range(10):
                    await asyncio.wait_for(session.perception.wait_through(body.publish()),2)
                await asyncio.sleep(0)
            assert body.reads == reads and len(body.operations) == moves
            if moves:
                assert body.operations[0][1].startswith("frontier:")
        finally:
            model.release.set()
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


@pytest.mark.parametrize("case,count,reason", [
    ("partial_block", 2, "AUTOMATIC_ESCAPE_CLEAR"),
    ("blocked_static", 1, "AUTOMATIC_ESCAPE_NO_PROGRESS"),
    ("partial_no_route", 1, "AUTOMATIC_ESCAPE_NO_ROUTE"),
    ("released_progress", 2, "AUTOMATIC_ESCAPE_CLEAR"),
    ("unknown_without_release", 1, "AUTOMATIC_CHILD_ENDED"),
    ("released_static", 1, "AUTOMATIC_CHILD_ENDED"),
    ("released_no_route", 1, "AUTOMATIC_ESCAPE_NO_ROUTE"),
    ("released_hold", 1, "HOLD"),
    ("released_danger_changed", 2, "AUTOMATIC_ESCAPE_CLEAR"),
])
def test_escape_continues_only_after_settled_partial_or_released_and_fresh_qualification(tmp_path, case, count, reason):
    class PartialPursuit(Pursuit):
        async def operate_retreat(self, target, ref, still_current):
            if self.operations:
                return await super().operate_retreat(target, ref, still_current)

            assert still_current()
            self.operations.append(("MOVE", target))
            released = case.startswith("released")
            unknown = released or case == "unknown_without_release"
            distance = 8.  # A receipt alone is not a position observation.
            actual_distance = 0 if case in {"blocked_static", "released_static"} else int(distance)
            if not unknown:
                self.x -= actual_distance
            self.walk = self.source = None
            self.arrival = None  # Failed child never asserts arrival.
            seq = self.publish(probe=f"{ref.request_id}:part:0:next")
            await self.session.perception.wait_through(seq)
            # No raw displacement or expected outcome is substituted for a
            # new independently observed ordinary Body position.
            if unknown:
                self.x -= actual_distance
            if case == "released_hold":
                self.physical_authority_held = True
            if case == "released_danger_changed":
                self.second_danger = True
            if not case.endswith("no_route"):
                self.new_lane()
                self.source = self.sequence + 1
            self.publish()
            if unknown:
                return FrontierMoveReceipt(ref, seq, "DESTINATION_UNCONFIRMED", target,
                    self.native_session, outcome="UNKNOWN", segments=1, forward=distance,
                    horizontal_distance=distance, pose_confirmed=False,
                    control_released=released, cause="POSE_UNCONFIRMED")
            return FrontierMoveReceipt(ref, seq, "DESTINATION_BLOCKED", target,
                self.native_session, outcome="FAILED", segments=1, forward=distance,
                horizontal_distance=distance, cause="FOOT_CLEARANCE")

    async def scenario():
        root = tmp_path / "self"
        create(root, "危険から離れたい。", [])
        body, model = PartialPursuit("continuous"), OneSelection(choose="MOVE")
        stop, worker, session = await started(root, model, body, explore_regions=False)
        body.session = session
        try:
            await until(lambda: any("automatic_escape_scope" in r
                                    for r in events(session, "RUN_ENDED")))
            rows = events(session, "RUN_ENDED")
            parent, = [r for r in rows if "automatic_escape_scope" in r]
            children = [r for r in rows if r.get("parent_run_id") == parent["run_id"]]
            assert len(body.operations) == len(children) == count
            assert len({c["request_id"] for c in children}) == count
            assert parent["reason"] == reason
            if case.startswith("released") or case == "unknown_without_release":
                assert children[0]["outcome"] == "UNKNOWN"
                assert children[0]["reason"] == "DESTINATION_UNCONFIRMED"
                assert "retreat_observation" not in children[0]
            else:
                assert children[0]["outcome"] == "FAILED"
                assert children[0]["reason"] == "DESTINATION_BLOCKED"
            if count == 2:
                assert children[1]["outcome"] == "SUCCESS"
                assert children[1]["reason"] == "DESTINATION_ARRIVED"
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


@pytest.mark.parametrize("case,reads,moves,terminal", [
    ("qualified", 1, 2, "AUTOMATIC_ESCAPE_CLEAR"),
    ("unconfirmed", 1, 1, "MOVE_INTENT_TERRAIN_UNKNOWN"),
    ("blocked", 0, 1, "AUTOMATIC_ESCAPE_NO_ROUTE"),
    ("different_danger", 1, 2, "AUTOMATIC_ESCAPE_CLEAR"),
    ("true_hold", 0, 1, "HOLD"),
])
def test_continuing_escape_read_only_direction_keeps_same_purpose(tmp_path, case, reads, moves, terminal):
    from relay_v02.walk import MoveIntentDirection, frontier_target

    class ProbePursuit(Pursuit):
        def __init__(self):
            super().__init__("continuous")
            self.probe_ready = False
            self.reads = 0

        def publish(self, **kwargs):
            seq = super().publish(**kwargs)
            if self.probe_ready and self.walk is None:
                frame = self.frames.get_nowait()
                row = MoveIntentDirection("left", (-1., 0.),
                    "BLOCKED" if case == "blocked" else "UNKNOWN",
                    "SUPPORT" if case == "blocked" else "TERRAIN_UNKNOWN", "b" * 64)
                self.frames.put_nowait(replace(frame, move_intent_directions=(row,)))
            return seq

        async def resolve_move_intent(self, target, ref):
            self.reads += 1
            assert self.reads == 1 and target.startswith("intent:")
            if case == "unconfirmed":
                return Receipt(ref, None, "MOVE_INTENT_TERRAIN_UNKNOWN")
            self.probe_ready = False
            self.new_lane()
            seq = self.offer(self.walk)
            await self.session.perception.wait_through(seq)
            return frontier_target(seq, "left")

        async def operate_retreat(self, target, ref, still_current):
            if self.operations:
                return await super().operate_retreat(target, ref, still_current)
            assert still_current()
            self.operations.append(("MOVE", target))
            self.x -= 16
            self.walk = self.source = None
            self.arrival = target, (float(self.x),64.,0.)
            seq = self.publish(probe=f"{ref.request_id}:part:0:next")
            await self.session.perception.wait_through(seq)
            self.arrival = None
            self.probe_ready = True
            if case == "different_danger":
                self.second_danger = True
            if case == "true_hold":
                self.physical_authority_held = True
            self.publish()
            return FrontierMoveReceipt(ref, seq, "DESTINATION_ARRIVED", target,
                self.native_session, outcome="SUCCESS", segments=1, forward=16., horizontal_distance=16.)

    async def scenario():
        root = tmp_path / "self"
        create(root, "危険から離れたい。", [])
        body, model = ProbePursuit(), OneSelection(choose="MOVE")
        stop, worker, session = await started(root, model, body, explore_regions=True)
        body.session = session
        try:
            await until(lambda: any("automatic_escape_scope" in r for r in events(session, "RUN_ENDED")))
            parent, = [r for r in events(session, "RUN_ENDED") if "automatic_escape_scope" in r]
            children = [r for r in events(session, "RUN_ENDED") if r.get("parent_run_id") == parent["run_id"]]
            assert body.reads == reads and len(body.operations) == moves
            assert parent["reason"] == terminal
            assert children[0]["reason"] == "DESTINATION_ARRIVED"
            assert len(children) == 1 + reads
            if case in ("qualified", "different_danger"):
                assert children[1]["reason"] == "DESTINATION_ARRIVED" and children[1]["outcome"] == "SUCCESS"
            if case == "unconfirmed":
                assert children[1]["outcome"] is None
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())
