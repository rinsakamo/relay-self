"""Destination diagnostics must not convert motion or pickup into arrival."""
from dataclasses import replace
from types import SimpleNamespace

from relay_v02.execution import Result
from relay_v02.move_evaluation import (
    PurposeAssessment,
    matched_move_frames,
    move_evaluation,
    purpose_measurements,
)
from relay_v02.observations import EnvironmentCell
from relay_v02.perception import Frame, State
from relay_v02.plugins import Ref
from relay_v02.walk import ItemCollection

REF = Ref("self", "session", "run", "request")
SCOPE = ("world", 1)


def sample(sequence, probe, where, cells, *, stocks=()):
    return Frame("self", "session", sequence, sequence, stocks, native_probe=probe,
                 subject_origin=where, subject_scope=SCOPE,
                 environment_cells=tuple(EnvironmentCell(*SCOPE, x, 0, 0, "stone") for x in cells))


class Perception:
    self_id = "self"
    session_id = "session"
    body_epoch = 1
    body_available = True
    body_sequence = 20

    def subscribe_frames(self, callback):
        self.callback = callback
        return lambda: None


def test_partial_move_and_positive_expansion_without_arrival():
    p = Perception()
    start = sample(2, "request:part:0:before", (0, 0, 0), (0, 1))
    after = sample(10, "request:part:0:next", (12, 5, 0), (1, 2, 3))
    result = Result(REF, "FAILED", "DESTINATION_BLOCKED", 1,
                    {"segments": 1, "after": 10}, settled_frame=after,
                    terminal_observed=True, move_frames=matched_move_frames(start, after, 1, p, 1))
    row = move_evaluation(result)
    assert row["arrival"] is False
    assert row["displacement_blocks"] == 13
    assert row["horizontal_blocks"] == 12
    assert row["positive_cells_not_in_before"] == 2
    assert result.outcome == "FAILED"


def test_unknown_pose_mismatched_frame_and_respawn_do_not_gain_measurement():
    p = Perception()
    start = sample(2, "request:part:0:before", (0, 0, 0), (0, 1))
    after = sample(10, "request:part:0:next", (12, 5, 0), (1, 2))
    base = Result(REF, "UNKNOWN", "DESTINATION_UNCONFIRMED", 1,
                  {"segments": 1, "after": 10}, terminal_observed=True)
    assert move_evaluation(base)["displacement_blocks"] is None
    assert matched_move_frames(start, replace(after, subject_scope=("other", 1)), 1, p, 1) is None
    assert matched_move_frames(start, after, 1, p, 1, before_sequence=3) is None
    p.body_epoch = 2
    assert matched_move_frames(start, after, 1, p, 1) is None


def test_pickup_without_arrival_and_stock_knowledge_are_independent():
    strategy = SimpleNamespace(world_scope=SCOPE, recipe=("subject", 5, 2),
                               purposes=(SimpleNamespace(goal_id="food", items=("apple",),
                                                         before_count=0, minimum=2),))
    result = Result(REF, "UNKNOWN", "DESTINATION_TARGET_LOST", 1,
                    {"after": 10, "collected_item": {"entity_id": 5, "born_seq": 2, "item": "apple", "count": 1}},
                    terminal_observed=True, collection=ItemCollection(5, 2, "apple", 1))
    after = sample(10, "request:part:0:next", (1, 0, 0), (0,), stocks=(State("Inventory", 1, "apple"),))
    measurement, = purpose_measurements(strategy, result, after)
    row = measurement.diagnostic()
    assert row["acquired_target_item"] == "apple" and row["observed_stock_delta"] == 1
    assert not row["goal_stock_satisfied"]
    missing = replace(after, percepts=())
    measurement, = purpose_measurements(strategy, result, missing)
    row = measurement.diagnostic()
    assert row["acquired_target_item"] == "apple" and row["observed_stock_delta"] is None
    wrong = replace(result, collection=ItemCollection(5, 3, "apple", 1))
    measurement, = purpose_measurements(strategy, wrong, after)
    row = measurement.diagnostic()
    assert row["acquired_target_item"] is None and row["observed_stock_delta"] == 1


def test_real_livebody_and_action_fixture_reports_partial_displacement(tmp_path, monkeypatch):
    import asyncio
    from itertools import count

    from adapters.mineflayer import v02_move
    from adapters.mineflayer.process_session import MineflayerProcessSession
    from adapters.mineflayer.v02_effects import EffectJournal
    from adapters.mineflayer.v02_live import LiveBody
    from relay_v02 import dev_trace as trace
    from relay_v02.decision import Skill
    from relay_v02.storage import create
    from test_v02_b1_stop import started
    from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK
    from test_v02_frontier_move_wire import TARGET, FrontierChild, WaitBackend

    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
    child = FrontierChild(journal, 4.5, "BLOCKED")
    metrics = []

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    monkeypatch.setattr(trace, "active", lambda: True)
    monkeypatch.setattr(trace, "emit", lambda event, **data: metrics.append(data)
                        if event == "world.move_evaluation" else None)

    async def scenario():
        world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
        stop, worker, session = await started(root, WaitBackend(), world)
        try:
            action, ref = session.execution.action, session.execution._ref()
            original_subscribe = session.perception.subscribe_frames
            captures = []
            def subscribe(receiver):
                captures.append(receiver)
                return original_subscribe(receiver)
            monkeypatch.setattr(session.perception, "subscribe_frames", subscribe)
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET), ref)
            assert (result.outcome, result.reason) == ("FAILED", "DESTINATION_BLOCKED")
            row, = [m for m in metrics if m["ref"] == ref]
            assert row["arrival"] is False and row["horizontal_blocks"] == 4.5
            assert row["displacement_blocks"] is None
            assert len(captures) == 1  # No telemetry-only subscriber.
            assert child.sent == ["start", "stop"] and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_collection_clears_only_the_matching_unproductive_purpose():
    from relay_v02.decision import Capability
    from relay_v02.failure_review import FailureReview, Purpose, Strategy

    food = Purpose("food", 1, ("apple",), 2, 0, "subject")
    other = Purpose("other", 1, ("wood",), 2, 0, "subject")
    strategy = Strategy("self", "session", 1, SCOPE, "food", "MOVE",
                        ("subject", 5, 2), (food, other))
    failure = FailureReview()
    first, second = (Capability._purpose_strategy(strategy, p) for p in (food, other))
    for tracked in (first, second):
        for n in (1, 2):
            failure.complete_purpose(tracked, n, f"old-{n}", stage="APPROACH_UNFINISHED",
                                     outcome="UNKNOWN", reason="DESTINATION_TARGET_LOST")
    assert len(failure.pending_purposes()) == 2
    after = sample(10, "request:part:0:next", (1, 0, 0), (0,))
    cap = SimpleNamespace(motive_scope=lambda: strategy.scope, failure_review=failure,
                          frontier_terminal=lambda _: after, perception=Perception(),
                          goals={}, _purpose_strategy=Capability._purpose_strategy,
                          _refresh_purpose_review=lambda _: None)
    result = Result(REF, "UNKNOWN", "DESTINATION_TARGET_LOST", 3,
                    {"after": 10, "native_session": "native",
                     "collected_item": {"entity_id": 5, "born_seq": 2, "item": "apple", "count": 1}},
                    terminal_observed=True, collection=ItemCollection(5, 2, "apple", 1))
    progress = tuple(dict(goal_id=p.goal_id, stage="APPROACH_UNFINISHED", outcome="UNKNOWN",
                          reason="DESTINATION_TARGET_LOST") for p in (food, other))
    Capability.completed_move(cap, strategy, result, assessment=PurposeAssessment(
        purpose_measurements(strategy, result, after), progress))
    assert tuple(x.strategy for x in failure.pending_purposes()) == (second,)
