"""Actual Context policies: one episode read and one shared review budget."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from relay_v02.budget import ThinkInputBudget
from relay_v02.decision import Candidate, Context, Goal, Skill
from relay_v02.dream_experience import DreamExperience
from relay_v02.plugins import Ref
from relay_v02.state import Understanding


class Past:
    def __init__(self, session):
        self.calls = []
        origin = str(uuid4())
        self.rows = tuple(
            DreamExperience(f"{origin}:{uuid4()}", "MOVE", "MOVE", "FAILED",
                            "DESTINATION_BLOCKED", "2026-12-01T00:00:00+00:00",
                            "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN", session,
                            target=(("kind", "frontier"), ("direction", direction)))
            for direction in ("forward", "left")
        )

    def dream_candidates(self, session, generation):
        self.calls.append((session, generation))
        return self.rows


def create_context(notes=()):
    session, self_id = str(uuid4()), str(uuid4())
    owner = SimpleNamespace(self_id=self_id, session_id=session, body_epoch=1, body_sequence=5)
    store = Understanding.initial(notes)
    state = SimpleNamespace(generation=2, understanding=store,
                            soul=SimpleNamespace(text="経験を慎重に振り返る。"))
    goal = Goal("recovery:RECOVER:self", 0.4, "回復したい", 4)
    candidate = Candidate(Skill("DREAM", "THINK", "Resting", "rest:4", profile="THINK"),
                          goal.goal_id, goal.strength)
    mem = Past(session)
    cap = SimpleNamespace(perception=owner, memory=mem, goals={goal.goal_id: goal},
                          rest_opening=4, dream=lambda: candidate,
                          current=lambda: {"health": 12, "stationary": 1, "resting": 1})
    ref = Ref(self_id, session, str(uuid4()), str(uuid4()))
    return Context(state, cap), cap, candidate, ref


def test_raw_only_normal_dream_has_two_fresh_refs_and_no_retrieval_per_frame():
    ctx, cap, candidate, ref = create_context()
    normal = ctx.compile_dream(candidate, ref, 4096)
    assert normal.presented_ids == frozenset()
    assert [x[0] for x in normal.experience_refs] == ["exp:1", "exp:2"]
    assert len(json.loads(normal.prompt)["experiences"]) == 2
    for seq in range(6, 20):
        cap.perception.body_sequence = seq
        assert ctx._required_think(candidate) is not None
        compact = ctx.compile_dream(candidate, ref, 4096, minimum=True)
        assert len(compact.experience_refs) == 1
        assert list(json.loads(compact.prompt)["experiences"]) == ["exp:1"]
    assert len(cap.memory.calls) == 1
    assert ctx.think_has_optional(normal)
    assert not ctx.think_has_optional(compact)
    assert compact.experience_refs[0][1] in cap.memory.rows
    assert ctx._dream_experiences(candidate) == cap.memory.rows
    next_one = Candidate(Skill("DREAM", "THINK", "Resting", "rest:20", profile="THINK"),
                         candidate.goal_id, candidate.score)
    cap.rest_opening = 20
    cap.dream = lambda: next_one
    ctx.compile_dream(next_one, ref, 4096)
    assert len(cap.memory.calls) == 2


def test_note_and_experience_share_single_two_item_budget():
    ctx, cap, candidate, ref = create_context(("古いnote1", "古いnote2"))
    normal = ctx.compile_dream(candidate, ref, 4096)
    assert len(normal.presented_ids) == len(normal.experience_refs) == 1
    raw = json.loads(normal.prompt)
    assert len(raw["subjects"]) == len(raw["experiences"]) == 1
    compact = ctx.compile_dream(candidate, ref, 4096, minimum=True)
    assert len(compact.presented_ids) + len(compact.experience_refs) == 1
    with pytest.raises(ThinkInputBudget):
        ctx.compile_dream(candidate, ref, 1)
    assert len(cap.memory.calls) == 1
