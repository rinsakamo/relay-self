"""World changes retire obsolete review openings, not the unresolved intention."""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.decision import LONG_GOAL_REVIEW
from relay_v02.long_goal import LongGoalCondition, LongGoalProposal
from relay_v02.memory import memory
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockWorldBody
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_choice_restoration import Backend, Body, choices, unchanged


class ReviewBody(Body):
    def __init__(self, danger):
        super().__init__(("EAT",), health=20, hunger=20, bread=2)
        self.danger = danger

    async def observe(self):
        frame = await MockWorldBody.observe(self)
        if frame.body_change == "DIED":
            return frame
        # Keep the standard fixture observations on ordinary/restore frames.
        return replace(frame, environment_features=(), observed_objects=(
            ObservedObjects(self.world, 1, (ObservedBlock(1, 64, 0, "chest"),), ())
            if self.world is not None else None
        ))

    def states(self):
        return tuple(
            replace(s, value=self.danger) if s.type == "Threat" else s
            for s in super().states()
        )


def restored_review(root):
    create(root, "現在の環境に合わせて前の目的を再検討したい。", [])
    state = restore(root)
    state.long_goals.accept(
        LongGoalProposal("以前の目的", (LongGoalCondition("inventory", "oak_log", 3),)),
        ("old-session", 0, "minecraft:overworld", 1),
    )
    with memory(root, state.self_id) as db:
        state.save(db, state.snapshot())


@pytest.mark.parametrize("same_scope", [True, False])
@pytest.mark.parametrize("danger", [0, 1])
def test_restored_review_has_one_fresh_opening_after_world_change(tmp_path, same_scope, danger):
    async def scenario():
        root = tmp_path / "self"
        restored_review(root)
        body, backend = ReviewBody(danger), Backend("DEFER")
        stop, worker, session = await started(root, backend, body)
        cap = session.execution.capability
        try:
            if not danger:
                await until(lambda: len(backend.prompts) == 1)
            await unchanged(session, body)
            assert len(backend.prompts) == (0 if danger else 1)
            prior = cap.goals[LONG_GOAL_REVIEW].sequence
            if not same_scope:
                body.world = "minecraft:the_nether"
            body.danger = 0
            await session.perception.wait_through(body.publish())
            expected = 2 if not danger and not same_scope else 1
            await until(lambda: len(backend.prompts) == expected)
            assert cap.long_goals.view()[0]["state"] == "REVIEW_REQUIRED"
            assert not cap.long_goals.active_conditions()
            assert not cap.long_goal_candidates()
            assert cap.curiosity_question(LONG_GOAL_REVIEW) is not None
            assert (cap.goals[LONG_GOAL_REVIEW].sequence != prior) is not same_scope
            await unchanged(session, body)
            assert len(backend.prompts) == expected
            assert choices(backend) == [["QUESTION"]] * expected
            assert not body.writes
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_scope_changes_before_danger_releases_review_opening(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        restored_review(root)
        body, backend = ReviewBody(1), Backend("DEFER")
        stop, worker, session = await started(root, backend, body)
        cap = session.execution.capability
        try:
            await unchanged(session, body)
            old = cap.goals[LONG_GOAL_REVIEW].sequence
            body.world = "minecraft:the_nether"
            await session.perception.wait_through(body.publish())
            await unchanged(session, body)
            assert not backend.prompts
            assert cap.goals[LONG_GOAL_REVIEW].sequence > old
            assert cap.curiosity_question(LONG_GOAL_REVIEW) is None
            body.danger = 0
            await session.perception.wait_through(body.publish())
            await until(lambda: len(backend.prompts) == 1)
            assert choices(backend) == [["QUESTION"]]
            await unchanged(session, body)
            assert len(backend.prompts) == 1
            assert not body.writes and not cap.long_goal_candidates()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_unknown_scope_and_death_do_not_authorize_plan_then_restore_review(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        restored_review(root)
        body, backend = ReviewBody(1), Backend("DEFER")
        stop, worker, session = await started(root, backend, body)
        cap = session.execution.capability
        try:
            await unchanged(session, body)
            assert not backend.prompts
            body.world = None
            body.danger = 0
            await session.perception.wait_through(body.publish())
            await unchanged(session, body)
            assert cap.long_goal_scope() is None
            assert not cap.curiosity_question(LONG_GOAL_REVIEW)
            assert not backend.prompts
            body.world = "minecraft:overworld"
            body.danger = 1
            await session.perception.wait_through(body.publish())
            await unchanged(session, body)
            assert not backend.prompts
            body.sequence += 1
            body.frames.put_nowait(Frame(*body.identity, body.sequence, 1,
                                         (State("BodyHealth", 0),), body_change="DIED"))
            await session.perception.wait_through(body.sequence)
            assert not cap.curiosity_question(LONG_GOAL_REVIEW)
            assert not cap.long_goal_candidates()
            body.danger = 0
            body.sequence += 1
            body.frames.put_nowait(Frame(*body.identity, body.sequence, 1,
                                         body.states(), body_change="RESTORED"))
            await session.perception.wait_through(body.sequence)
            await unchanged(session, body)
            await until(lambda: len(backend.prompts) == 1)
            assert choices(backend) == [["QUESTION"]]
            assert not body.writes and not cap.long_goal_candidates()
            assert cap.long_goals.view()[0]["state"] == "REVIEW_REQUIRED"
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
