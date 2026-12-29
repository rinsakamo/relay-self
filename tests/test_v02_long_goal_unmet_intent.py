"""An accepted intention survives temporary lack of evidence or local means."""

from dataclasses import replace

import pytest

from relay_v02.decision import LONG_GOAL_REVIEW
from relay_v02.long_goal import LongGoalCondition, LongGoalProposal
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import State
from relay_v02.prerequisites import CarriedStock
from test_v02_long_goal_candidate import setup


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("kind", ["inventory", "terrain", "fixture"])
def test_unreadable_condition_retains_same_intention_and_only_one_review(tmp_path, first, kind):
    cap, ctx, feed = setup(tmp_path)
    cap.question_enabled = True
    feed(stock=1)
    p = cap.perception
    cell = (0, 64, 1)
    condition = (
        LongGoalCondition("inventory", "oak_planks", 8) if kind == "inventory"
        else LongGoalCondition(kind, "air" if kind == "terrain" else "chest", cell=cell)
    )
    previous = () if first else (LongGoalCondition("inventory", "oak_log", 1),)
    plan = LongGoalProposal("以前に選んだ目的", (*previous, condition))
    cap.long_goals.accept(plan, cap.long_goal_scope())
    feed(stock=1)
    key = cap._long_goal_key(condition)
    assert cap.long_goals.view()[0]["index"] == int(not first)
    assert key in cap.goals
    opening = cap.goals[key].sequence

    def unreadable():
        frame = p.body_frame
        percepts = tuple(s for s in frame.percepts if kind != "inventory"
                         or (s.type != "Inventory" or s.subject != "oak_planks"))
        assert p.receive(replace(frame, sequence=frame.sequence+1, percepts=percepts,
                                  observed_objects=ObservedObjects("overworld", 1, (ObservedBlock(0, 63, 0, "stone"),), ()),
                                  carried_stock=None if kind == "inventory" else frame.carried_stock))
        return cap.refresh_long_goals()

    assert unreadable()
    assert cap.long_goals.view()[0]["state"] == "WAITING_OBSERVATION"
    assert cap.goals[key].sequence == opening
    assert not cap.long_goals.active_conditions()
    assert not cap.long_goal_candidates()  # no fresh look/walk grant in this fixture
    review = cap.curiosity_question(LONG_GOAL_REVIEW)
    assert review is not None
    assert any(c and c.goal_id == LONG_GOAL_REVIEW for c in ctx.compile(4096)[1].values())
    review_sequence = review.question_opening
    for _ in range(20):
        assert not unreadable()
        assert cap.curiosity_question(LONG_GOAL_REVIEW).question_opening == review_sequence
    cap.finish_question(review)
    assert not unreadable() and cap.curiosity_question(LONG_GOAL_REVIEW) is None
    assert cap.goals[key].sequence == opening
    # Same world positive re-observation, not a receipt/absence inference.
    frame = p.body_frame
    if kind == "inventory":
        frame = replace(frame, percepts=(*frame.percepts, State("Inventory", 8, "oak_planks")),
                        carried_stock=CarriedStock((("oak_planks", 8), ("oak_log", 2), ("bread", 1), ("birch_log", 2))))
    else:
        if kind == "terrain":
            from relay_v02.observations import EnvironmentCell
            frame = replace(frame, environment_cells=(EnvironmentCell("overworld", 1, *cell, "air"),))
        else:
            frame = replace(frame, observed_objects=ObservedObjects("overworld", 1,
                            (ObservedBlock(*cell, "chest"),), ()))
    assert p.receive(replace(frame, sequence=frame.sequence+1))
    cap.refresh_long_goals()
    assert cap.long_goals.view()[0]["state"] == "COMPLETED"
    assert key not in cap.goals


def test_condition_survives_unknown_but_world_change_has_no_old_authority(tmp_path):
    cap, _, feed = setup(tmp_path)
    feed()
    condition = LongGoalCondition("inventory", "oak_planks", 8)
    cap.long_goals.accept(LongGoalProposal("以前に選んだ目的", (condition,)), cap.long_goal_scope())
    feed()
    key = cap._long_goal_key(condition)
    assert key in cap.goals
    p = cap.perception
    frame = p.body_frame
    assert p.receive(replace(frame, sequence=frame.sequence+1, carried_stock=None,
                              percepts=tuple(s for s in frame.percepts
                                             if s.type != "Inventory" or s.subject != "oak_planks")))
    cap.refresh_long_goals()
    assert key in cap.goals and not cap.long_goal_candidates()
    frame = p.body_frame
    assert p.receive(replace(frame, sequence=frame.sequence+1,
                              observed_objects=ObservedObjects("overworld", 2,
                                  (ObservedBlock(0, 63, 0, "stone"),), ())))
    cap.refresh_long_goals()
    assert cap.long_goals.view()[0]["state"] == "REVIEW_REQUIRED"
    assert key not in cap.goals and not cap.long_goal_candidates()


def test_material_goal_ties_actual_inventory_shortage_to_search_feedback(tmp_path):
    cap, _, feed = setup(tmp_path)
    feed(stock=1)
    condition = LongGoalCondition("inventory", "oak_planks", 8)
    cap.long_goals.accept(LongGoalProposal("不足物資を探す", (condition,)), cap.long_goal_scope())
    feed(stock=1)
    key = cap._long_goal_key(condition)
    purpose, = cap._purpose_basis((key,))
    assert purpose.items == ("oak_planks",) and purpose.minimum == 8 and purpose.before_count == 1
    assert any(c.skill.operation == "CRAFT" for c in cap.long_goal_candidates())
    feed(stock=8)
    assert not cap._purpose_basis((key,))
    assert cap.long_goals.view()[0]["state"] == "COMPLETED"


def test_temporarily_unscoped_sample_keeps_book_without_old_authority(tmp_path):
    cap, _, feed = setup(tmp_path)
    feed()
    condition = LongGoalCondition("inventory", "oak_planks", 8)
    cap.long_goals.accept(LongGoalProposal("以前に選んだ目的", (condition,)), cap.long_goal_scope())
    feed()
    p = cap.perception
    old = p.body_frame
    assert p.receive(replace(old, sequence=old.sequence+1, observed_objects=None))
    cap.refresh_long_goals()
    assert cap.long_goal_scope() is None
    assert cap.long_goals.view()[0]["state"] == "WAITING_OBSERVATION"
    assert not cap.long_goal_candidates()
    assert p.receive(replace(old, sequence=p.sequence+1))
    cap.refresh_long_goals()
    assert cap.long_goals.view()[0]["state"] == "ACTIVE"
    assert any(c.skill.operation == "CRAFT" for c in cap.long_goal_candidates())


def test_waiting_terrain_runtime_normal_observation_and_defer(tmp_path):
    import asyncio

    from relay_v02.decision import SEARCH_REQUIREMENT_MOTIVE
    from relay_v02.observations import EnvironmentCell
    from relay_v02.storage import create
    from test_v02_a2 import until
    from test_v02_b1_stop import started
    from test_v02_c_walk_runtime import Trace
    from test_v02_open_frontier_matched import SurveyedWorld

    cell = (0, 64, 32)

    class WaitingBody(SurveyedWorld):
        def __init__(self):
            self.terrain = None
            super().__init__()

        def publish(self, **kw):
            seq = super().publish(**kw)
            if self.terrain is not None:
                frame = self.frames.get_nowait()
                self.frames.put_nowait(replace(
                    frame, environment_cells=(EnvironmentCell("minecraft:overworld", 1, *cell, self.terrain),)
                ))
            return seq

    async def scenario():
        root = tmp_path / "self"
        create(root, "以前考えた目的を必要に応じて確かめたい。", [])
        body, model = WaitingBody(), Trace()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        cap = session.execution.capability
        try:
            body.terrain = "flower"  # independent fixture fact; definitely not air
            await session.perception.wait_through(body.grant(()))
            condition = LongGoalCondition("terrain", "air", cell=cell)
            assert cap.long_goals.accept(LongGoalProposal("以前の地形条件を確かめる", (condition,)),
                                         cap.long_goal_scope())
            await session.perception.wait_through(body.grant(()))
            key = cap._long_goal_key(condition)
            assert key in cap.goals
            assert cap.long_goals.view()[0]["state"] == "ACTIVE"
            body.terrain = None
            await session.perception.wait_through(body.grant(("forward",)))
            await until(lambda: len(model.prompts) == 1)
            assert cap.long_goals.view()[0]["state"] == "WAITING_OBSERVATION"
            assert key in cap.goals
            rows = tuple(cap.long_goal_candidates())
            assert rows and all(c.skill.operation == "MOVE" and c.action_motive == SEARCH_REQUIREMENT_MOTIVE
                                for c in rows)
            assert any(row != "DEFER" and "exploration_move" in row for row in model.prompts[0].values())
            for _ in range(20):
                await session.perception.wait_through(body.grant(("forward",)))
            assert len(model.prompts) == 1 and not body.operations
            assert cap.long_goals.view()[0]["state"] == "WAITING_OBSERVATION"
            body.terrain = "air"
            await session.perception.wait_through(body.grant(()))
            assert cap.long_goals.view()[0]["state"] == "COMPLETED"
            assert key not in cap.goals and not cap.long_goal_candidates()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
