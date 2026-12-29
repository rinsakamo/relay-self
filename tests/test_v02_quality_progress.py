"""Purpose progress is independent of settled physical success."""
import asyncio

from relay_v02.decision import REVIEW_MOVE_GOAL
from relay_v02.failure_review import FailureReview, Strategy
from relay_v02.storage import create
from relay_v02.walk import WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_choice_restoration import ordinary_context_fit
from test_v02_frontier_revisit_purpose import ReviewTrace, RevisitWorld


class TravelWorld(RevisitWorld):
    def _walk(self):
        return WalkView("forward", origin_xz=(0., self.z), direction_xz=(0., 1.))


def test_distinct_successful_routes_can_review_same_shortage(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "Find food.", [])
        model, body = ReviewTrace(choose="MOVE"), TravelWorld()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        reviewed = False
        try:
            cap = session.execution.capability
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            for count in range(2, 54):
                await session.perception.wait_through(body.update())
                await until(lambda: len(events(session, "RUN_ENDED")) == count)
                review = cap.goals.get(REVIEW_MOVE_GOAL)
                reviewed |= bool(review is not None and review.review.strategy.recipe[0] == "purpose")
            rows = events(session, "RUN_ENDED")
            assert len(body.operations) == 53
            assert all(r["outcome"] == "SUCCESS" and r["reason"] == "DESTINATION_ARRIVED" for r in rows)
            assert all(any(p["stage"] == "RESOURCE_NOT_OBSERVED" and p["before_count"] == p["after_count"] == 0
                           for p in r.get("purpose_progress", ())) for r in rows)
            assert reviewed
            model.choose = None
            await session.perception.wait_through(body.update())
            await until(lambda: session.execution.defers > 0)
            candidates = ordinary_context_fit(session.execution.cognition.context)
            assert any(c.goal_id == REVIEW_MOVE_GOAL for c in candidates)
            for _ in range(6):
                await session.perception.wait_through(body.update())
            prompts = len(model.prompts)
            for _ in range(20):
                await session.perception.wait_through(body.update())
            assert len(model.prompts) == prompts
            body.bread = 8
            await session.perception.wait_through(body.update())
            review = cap.goals.get(REVIEW_MOVE_GOAL)
            assert review is None or review.strength == 0 or not cap.purpose_review_current(review.review)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())


def test_purpose_review_stages_and_scope_are_not_physical_failure():
    r = FailureReview()
    s = Strategy("self", "session", 0, ("world", 1), "food", "MOVE", ("purpose", 1, "basis"))
    def record(n, stage, *, strategy=s, outcome="SUCCESS", reason="DESTINATION_ARRIVED"):
        return r.complete_purpose(strategy, n, f"run{n}", stage=stage, outcome=outcome, reason=reason)
    assert record(1, "RESOURCE_NOT_OBSERVED") is None
    assert record(2, "RESOURCE_RECOGNIZED") is None  # positive progress resets streak
    review = record(3, "APPROACH_UNFINISHED", outcome="UNKNOWN", reason="DESTINATION_LIMIT")
    assert review.view()["unproductive_searches"][1]["outcome"] == "UNKNOWN"
    assert review.search_stalled and r.matches(review, 3, s.scope)
    assert record(4, "APPROACH_UNFINISHED", outcome="UNKNOWN", reason="DESTINATION_TARGET_LOST") is None
    assert record(5, "APPROACH_REACHED") is None  # now actually arrived, not acquired
    assert not r.matches(review, 5, s.scope)
    assert record(6, "APPROACH_REACHED") is not None
    assert record(7, "ACQUIRED") is None
    assert not r.search_exhausted(s)
    assert record(8, "RESOURCE_NOT_OBSERVED", outcome="UNKNOWN", reason="DESTINATION_LIMIT") is None
    assert record(9, "RESOURCE_NOT_OBSERVED", outcome="FAILED", reason="DESTINATION_BLOCKED") is None
    other = Strategy("self", "session", 0, ("other", 1), "food", "MOVE", s.recipe)
    assert record(10, "RESOURCE_NOT_OBSERVED", strategy=other) is None
    assert record(11, "RESOURCE_NOT_OBSERVED") is None


def test_unconsumed_purpose_evidence_survives_frames_and_other_motive():
    r = FailureReview()
    x = Strategy("self", "session", 0, ("world", 1), "food", "MOVE", ("purpose", 1, "basis"))
    y = Strategy("self", "session", 0, ("world", 1), "wood", "MOVE", ("purpose", 1, "basis"))
    def record(s, n):
        return r.complete_purpose(s, n, f"run{n}", stage="RESOURCE_NOT_OBSERVED",
                                  outcome="SUCCESS", reason="DESTINATION_ARRIVED")
    assert record(x, 1) is None and record(y, 1) is None
    a, b = record(x, 2), record(y, 2)
    assert r.matches(a, 400, x.scope) and r.matches(b, 400, y.scope)
    assert r.pending_purposes() == (a, b)
    assert r.consume(a)
    assert r.pending_purposes() == (b,)
    assert record(x, 500) is None
    assert r.pending_purposes() == (b,)
