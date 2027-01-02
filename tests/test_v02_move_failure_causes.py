"""Separate native plan exhaustion from measured control failure on the same established wire."""
import asyncio
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerDestinationStatus,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.area_exploration import AREA_GOAL, AreaExploration
from relay_v02.decision import Skill
from relay_v02.observations import EnvironmentFeature
from relay_v02.storage import create
from relay_v02.walk import frontier_target
from test_v02_a2 import until
from test_v02_area_move_history import frame, offer
from test_v02_b1_stop import events, started
from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK, journal_runs
from test_v02_c_walk_runtime import Trace
from test_v02_frontier_goal import FrontierWorld
from test_v02_frontier_move_wire import TARGET, FrontierChild, WaitBackend


class CauseChild(FrontierChild):
    def __init__(self, journal, cause):
        self.cause = cause
        super().__init__(journal, 3.5, "NO_PROGRESS")

    def emit(self, kind, request_id=None):
        if self.terminal_status is not None:
            self.terminal_status["cause"] = self.cause
        super().emit(kind, request_id)


@pytest.mark.parametrize("cause", ["PLAN_NO_PROGRESS", "CONTROL_NO_PROGRESS", "NO_PROGRESS"])
def test_reason_crosses_real_codec_live_action_and_sqlite(tmp_path, monkeypatch, cause):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
    child = CauseChild(journal, cause)

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)

    async def scenario():
        world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, WaitBackend(), world)
        try:
            action, ref = session.execution.action, session.execution._ref()
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET), ref)
            assert (result.outcome, result.reason) == ("FAILED", "DESTINATION_NO_PROGRESS")
            assert result.evidence["move_stop_reason"] == cause
            assert result.evidence["stopped_route"]["reason"] == cause
            assert result.evidence["progress_blocks"] == pytest.approx(3.5)
            assert result.evidence["horizontal_blocks"] == pytest.approx(3.5)
            assert child.sent == ["start", "stop"]
            assert journal.ready() and journal_runs(journal.path, child) == {ref.run_id}
            assert not world._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


class FailedFrontier(FrontierWorld):
    def __init__(self, *, cause, confirmed):
        self.cause, self.confirmed = cause, confirmed
        super().__init__()

    async def operate(self, operation, target, ref):
        result = await super().operate(operation, target, ref)
        return replace(result, outcome="FAILED" if self.confirmed else "UNKNOWN",
                       reason="DESTINATION_NO_PROGRESS" if self.confirmed else "DESTINATION_UNCONFIRMED",
                       pose_confirmed=self.confirmed, cause=self.cause)


@pytest.mark.parametrize(("cause", "confirmed", "blocked"), [
    ("PLAN_NO_PROGRESS", True, False),
    ("CONTROL_NO_PROGRESS", True, False),
    ("POSE_UNCONFIRMED", False, False),
])
def test_runtime_reconsiders_only_changed_local_evidence(tmp_path, cause, confirmed, blocked):
    async def scenario():
        root = tmp_path / "self"
        create(root, "先の地形を確かめたい。", [])
        model, body = Trace(choose="MOVE"), FailedFrontier(cause=cause, confirmed=confirmed)
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            ended, = events(session, "RUN_ENDED")
            assert ended["native_evidence"]["move_stop_reason"] == cause
            area = session.execution.capability.area
            model.choose = None
            if not confirmed:
                # A released pulse with unconfirmed pose may not mark a guessed landing.
                assert not area._obstructions
                assert len(area._uncertain) == 1
                return
            assert area._obstructions
            record, = area._obstructions.values()
            assert record.blocked is blocked
            assert record.reason == cause and record.cell == (0, 64, 3)
            assert AREA_GOAL in session.execution.capability.goals
            for _ in range(30):
                await session.perception.wait_through(body.update())
            assert len(model.prompts) == len(body.operations) == 1
            assert not any(c.frontier for c in session.execution.capability.candidates())
            body.feature = (EnvironmentFeature("height_change", "front", 2),)
            await session.perception.wait_through(body.update())
            await until(lambda: session.execution.defers == 1)
            assert any(c.frontier for c in session.execution.capability.candidates())
            assert len(model.prompts) == 2 and len(body.operations) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_only_observed_same_cell_failure_evidence_is_retained():
    area = AreaExploration()
    initial = (EnvironmentFeature("height_change", "front", 3),)
    departure = offer(area, frame(1, features=initial))
    changed = (EnvironmentFeature("height_change", "front", 2),)
    area.finish_move(departure, frame(2, features=changed, walk=False), blocked=True,
                     reason="FOOT_CLEARANCE")
    assert offer(area, frame(3, features=changed)) is None
    assert offer(area, frame(4, features=initial)) == departure


def test_no_progress_cause_is_not_permission_to_arrive():
    with pytest.raises(MineflayerAdapterProtocolError):
        MineflayerDestinationStatus(frontier_target(2), "ARRIVED", cause="PLAN_NO_PROGRESS")


@pytest.mark.parametrize("cause,outcome,reason,alternate", [
    ("PLAN_NO_PROGRESS", "FAILED", "DESTINATION_NO_PROGRESS", True),
    ("TERRAIN_UNKNOWN", "UNKNOWN", "DESTINATION_UNCONFIRMED", True),
    ("CONTROL_NO_PROGRESS", "FAILED", "DESTINATION_NO_PROGRESS", True),
    ("FOOT_CLEARANCE", "FAILED", "DESTINATION_BLOCKED", False),
])
def test_runtime_no_new_motive_until_real_need_changes(tmp_path, cause, outcome, reason, alternate):
    from relay_v02.plugins import FrontierMoveReceipt
    from relay_v02.survival import FOOD_RESERVE_GOAL
    from test_v02_quality_motive_aggregation import MotiveWorld

    class StillBody(MotiveWorld):
        async def operate(self, operation, target, ref):
            assert (operation, target) == ("MOVE", frontier_target(self.source))
            self.operations.append((operation, target))
            self.walk = None
            self.source = None
            seq = self.publish(probe=f"{ref.request_id}:part:0:next")
            return FrontierMoveReceipt(ref, seq, reason, target,
                                       self.native_session, outcome=outcome, segments=1,
                                       forward=0., horizontal_distance=0., cause=cause)

    async def scenario():
        root = tmp_path / "self"
        create(root, "周囲を調べたい。", [], world="minecraft")
        model, body = Trace(choose="MOVE"), StillBody(hunger=20, stock=4, danger=0)
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            ended, = events(session, "RUN_ENDED")
            assert ended["native_evidence"]["move_stop_reason"] == cause
            cap = session.execution.capability
            model.choose = None
            for _ in range(100):
                await session.perception.wait_through(body.update())
            assert len(body.operations) == 1
            count = len(model.prompts)
            for _ in range(100):
                await session.perception.wait_through(body.update())
            assert len(model.prompts) == count
            assert not any(c.frontier for c in cap.candidates(goal_limit=None))
            body.stock = 0  # New real shortage, not a regranted sequence.
            await session.perception.wait_through(body.update())
            physical = [c for c in cap.candidates(goal_limit=None, all_motives=True) if c.frontier]
            assert bool(physical) is alternate
            if alternate:
                assert all(c.goal_id == FOOD_RESERVE_GOAL for c in physical)
                assert session.execution.current_move(physical[0]) is not None
                await until(lambda: any(
                    row != "DEFER" and row.get("goal_id") == FOOD_RESERVE_GOAL
                    and row["skill"]["operation"] == "MOVE"
                    for menu in model.prompts[count:] for row in menu.values()))
            else:
                assert not any(c.frontier for c in session.execution.cognition.context.presentable())
            # The user never authorizes a fresh write merely from a wake.
            for _ in range(100):
                await session.perception.wait_through(body.update())
            after = len(model.prompts)
            for _ in range(100):
                await session.perception.wait_through(body.update())
            assert len(model.prompts) == after
            assert len(body.operations) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_frontier_retry_identity_ignores_unrelated_observation_not_positive_local_change():
    from relay_v02.area_exploration import FrontierAttempt
    from relay_v02.decision import Candidate

    scope = ("self", "session", 1, "world", 1)
    evidence = ((), ((("world", 1, 0, 64, 1), "support"),),
                ((7, 1, 20, 64, 20, False),), (), ())
    route = FrontierAttempt(scope, (0,64,0), (0,1000), "forward", evidence, sequence=1)
    prior = Candidate(Skill("MOVE", "MOVE", "StepOpen", frontier_target(1)), AREA_GOAL, .07, frontier=route)

    def offered(e, heading=route.heading):
        return replace(prior, skill=replace(prior.skill, target=frontier_target(2)),
                       frontier=replace(route, evidence=e, sequence=2, heading=heading))

    unrelated = evidence[:2] + (((8,1,20,64,20,False),),) + evidence[3:]
    assert offered(unrelated).same_retry_target(prior)
    changed = (evidence[0], ((("world",1,0,64,1), "air"),), *evidence[2:])
    assert not offered(changed).same_retry_target(prior)
    assert not offered(evidence, heading=(1000,0)).same_retry_target(prior)


def test_stationary_positive_frontier_reopens_once_at_age_band_after_plan_uncertainty(tmp_path):
    from relay_v02.plugins import FrontierMoveReceipt
    from test_v02_quality_motive_aggregation import MotiveWorld

    class StillBody(MotiveWorld):
        observed = 10_000

        def publish(self, **kwargs):
            seq = super().publish(**kwargs)
            self.frames.put_nowait(replace(self.frames.get_nowait(), observed_at=self.observed))
            return seq

        async def operate(self, operation, target, ref):
            self.operations.append((operation, target))
            self.walk = None
            self.source = None
            seq = self.publish(probe=f"{ref.request_id}:part:0:next")
            return FrontierMoveReceipt(ref, seq, "DESTINATION_NO_PROGRESS", target,
                                       self.native_session, outcome="FAILED", segments=1,
                                       forward=0., horizontal_distance=0., cause="PLAN_NO_PROGRESS")

    async def scenario():
        root = tmp_path / "self"
        create(root, "周囲を調べたい。", [], world="minecraft")
        model, body = Trace(choose="MOVE"), StillBody(hunger=20, stock=4, danger=0)
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            model.choose = None
            for _ in range(20):
                await session.perception.wait_through(body.update())
            count = len(model.prompts)
            assert not any(c.frontier for c in session.execution.cognition.context.presentable())
            body.observed = 70_010
            await session.perception.wait_through(body.update())
            await until(lambda: len(model.prompts) > count)
            assert any(row != "DEFER" and row["skill"]["operation"] == "MOVE"
                       for row in model.prompts[-1].values())
            await until(lambda: session.execution.defers >= 1)
            after = len(model.prompts)
            # No polling on unchanged accepted observations below the
            # preference half-life. Another explicit DEFER may mature again.
            for index in range(20):
                body.observed += 10 + index
                await session.perception.wait_through(body.update())
            assert len(model.prompts) == after
            body.observed += 7_501
            await session.perception.wait_through(body.update())
            await until(lambda: len(model.prompts) > after)
            assert len(body.operations) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
