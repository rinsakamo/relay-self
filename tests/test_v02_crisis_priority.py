"""Shared strongest crisis band, without a forced response or species policy."""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.decision import COMBAT_GOAL, THREAT_GOAL, Capability, Goal, Schema
from relay_v02.equipment import EquipmentView
from relay_v02.experience_confidence import complete_condition, condition_key
from relay_v02.memory import memory
from relay_v02.perception import NearbySubject, Perception
from relay_v02.storage import create
from relay_v02.survival import HUNGER_GOAL
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_combat_matched import ExchangeBody, HistoryThenDefer, actual_prompt, run_comparison
from test_v02_subjective_danger import frame


@pytest.mark.parametrize("kind,hint,distance,closing,acute", [
    ("zombie", True, 2, False, True),
    ("strange_hazard", True, 2, False, True),
    ("skeleton", True, 7, True, True),
    ("skeleton", True, 15, False, False),
    ("sheep", False, 2, True, False),
    ("unknown", None, 2, True, False),
])
def test_crisis_strength_band_requires_current_positive_danger(tmp_path, kind, hint, distance, closing, acute):
    root = tmp_path / "self"
    ident = create(root, "fixture", [])
    p = Perception(ident, "session")
    with memory(root, ident) as db:
        cap = Capability(p, db)
        schema = cap.exploration = Schema(cap.replace, danger_known=lambda _, known: known)
        if closing:
            schema.observe_surroundings(frame(p, 1, kind, 12, hint=hint))
        schema.observe_surroundings(frame(p, 2, kind, distance, hint=hint))
        top_ordinary = Goal("test:ORDINARY:self", 1., "fixture", 2)
        existing_critical_hunger = Goal(HUNGER_GOAL, 1., "fixture", 2)
        pair = [g for g in cap.goals.values() if g.goal_id in (THREAT_GOAL, COMBAT_GOAL)]
        if hint is not True:
            assert not pair
            return
        assert len(pair) == 2 and all(g.crisis is acute for g in pair)
        if acute:
            assert all(.9 <= g.strength <= 1 for g in pair)
            assert {g.goal_id for g in cap.ranked_goals([top_ordinary, *pair])[:2]} == {THREAT_GOAL, COMBAT_GOAL}
            assert cap.ranked_goals([existing_critical_hunger, *pair])[0] == existing_critical_hunger
        else:
            assert cap.ranked_goals([top_ordinary, *pair])[0] == top_ordinary
        # Disappearing/unconfirmed danger cannot retain crisis admission.
        schema.observe_surroundings(frame(p, 3, empty=True, complete=False))
        assert not any(g.crisis for g in cap.goals.values() if g.goal_id in (THREAT_GOAL, COMBAT_GOAL))


def test_matched_hp_comparison_changes_combat_vs_escape_not_capability(tmp_path):
    def scores(prompt):
        return {row["goal_id"]: row["score"] for row in prompt["options"].values()
                if row != "DEFER" and row["goal_id"] in (THREAT_GOAL, COMBAT_GOAL)}

    favorable = scores(run_comparison(tmp_path / "favorable", "hit16"))
    unfavorable = scores(run_comparison(tmp_path / "unfavorable", "harm16"))
    assert favorable[COMBAT_GOAL] > favorable[THREAT_GOAL] >= .9
    assert unfavorable[THREAT_GOAL] > unfavorable[COMBAT_GOAL] >= .9


@pytest.mark.parametrize('exploration', [False, True])
def test_real_runtime_imminent_pair_competes_and_keeps_l1_free(tmp_path, exploration):
    async def scenario():
        root = tmp_path / "self"
        create(root, "危険の前でも自分で選ぶ。", [])
        body = ExchangeBody(health=16)
        body.hunger = 3
        model = HistoryThenDefer()
        stop, worker, session = await started(root, model, body, explore_regions=exploration)
        body.session = session
        try:
            await until(lambda: bool(model.full_prompts))
            prompt = actual_prompt(session)
            goals = {r["goal_id"] for r in prompt["options"].values() if r != "DEFER"}
            assert goals == {THREAT_GOAL, COMBAT_GOAL}
            assert "DEFER" in prompt["options"].values()
            assert not body.operations
            body.skeleton = NearbySubject(17, 1, "skeleton", (15., 0., 0.), True)
            await session.perception.wait_through(body.publish())
            assert session.execution.capability.goals[THREAT_GOAL].crisis is False
            assert session.execution.capability.goals[COMBAT_GOAL].crisis is False
            assert not body.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_offhand_gear_change_has_distinct_comparable_condition():
    facts = {"BodyInWater": 0, "BodySubmerged": 0}
    p = Perception("self", "session")
    base = frame(p, 1)
    old = condition_key(replace(base, equipment=EquipmentView((0,) * 40)), facts)
    empty = condition_key(replace(base, equipment=EquipmentView((0,) * 41)), facts)
    shield = condition_key(replace(base, equipment=EquipmentView((0,) * 40 + (26,))), facts)
    assert len({old, empty, shield}) == 3
    assert all(complete_condition(cond) for cond in (old, empty, shield))
    assert "shield" in shield
