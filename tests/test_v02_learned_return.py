"""Current place references are intentions, not safety or movement authority."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

from relay_v02.decision import LONG_GOAL_REVIEW
from relay_v02.home_knowledge import CurrentHome
from relay_v02.long_goal import LongGoalCondition, LongGoalProposal
from relay_v02.memory import INNATE
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import Ref
from relay_v02.think import parse_question
from relay_v02.walk import WalkDestination, WalkView
from test_v02_sc12_selection import fixture


def test_learned_location_is_a_competing_goal_with_fresh_physical_evidence(tmp_path):
    cap, context = fixture(tmp_path)
    p = cap.perception
    cap.question_enabled = True
    cap.operations = frozenset({"MOVE", "REST", "EAT"})
    cap.memory = SimpleNamespace(
        classify=INNATE["mock"].get,
        classified=lambda category: tuple(k for k, v in INNATE["mock"].items() if v == category),
        recent_experience=lambda *_a, **_kw: (), retrieve=lambda *_a, **_kw: (),
        retrieve_historical=lambda *_a, **_kw: (), retrieve_questions=lambda *_a, **_kw: (),
        action_verification_candidates=lambda *_a, **_kw: (),
        verification_candidates=lambda *_a, **_kw: (),
    )
    scope = ("minecraft:overworld", 1)

    def feed(seq, *, offer=True, place=True, pos=0, world=scope, hunger=8):
        facts = tuple(State(name, value) for name, value in (
            ("BodyHealth", 7), ("BodyHunger", hunger), ("Threat", 0), ("Stationary", 1),
            ("NearbyReady", 1), ("HandReady", 1), ("Daylight", 1),
            ("PositionX", 0), ("PositionY", 64), ("PositionZ", pos),
        )) + (State("Inventory", 0, "bread"), State("Inventory", 0, "apple"))
        if offer:
            facts += (State("StepTarget", seq), State("StepOpen", 1), State("AtStep", 0))
        frame = Frame(p.self_id, p.session_id, seq, seq * 1000, facts,
                      observed_objects=ObservedObjects(*world, (ObservedBlock(1, 64, 0, "grass_block"),), ()),
                      current_home=CurrentHome(*world, (0, 64, 4)) if place else None,
                      walk=WalkView("forward", route_only=True, origin_xz=(0., float(pos)), direction_xz=(0., 1.),
                                    fixed_destinations=(WalkDestination(seq, 0, 64, 4, "nearby", "home"),))
                      if offer else None)
        p.receive(frame)
        return frame

    frame = feed(3)
    cap.refresh_target_need()
    candidate = cap.question()
    assert candidate is not None
    request = context.compile_question(candidate, Ref(p.self_id, p.session_id, "1" * 32, "2" * 32), 4096)
    assert request is not None
    alias, condition = next((a, c) for a, c in request.long_goal_options if c.kind == "location")
    assert json.loads(request.prompt)["long_goal_location_evidence"][alias] == "CURRENT_REOBSERVED_PREVIOUS_SLEEP_SITE"
    assert not cap.long_goal_candidates()  # learned intent is optional
    response = json.dumps({"result": {"question": "以前眠れた地点に戻れるか？", "hypotheses": [],
                                      "intent": {"kind": "LONG_GOAL", "proposal": {
                                          "purpose": "以前眠れた地点で休めるか確かめる",
                                          "steps": [{"ref": alias}], "maintain": []}}}})
    result = parse_question(request, response)
    assert result is not None
    assert condition.truth(frame, cap.long_goal_scope()) is False
    feed(4, offer=False)
    assert not cap.offer_long_goal(result)  # old thought cannot revive a grant
    feed(5, hunger=20)
    assert cap.offer_long_goal(result)
    prompt, options, _ = context.compile(8192)
    assert any(c and c.skill.operation == "MOVE" and c.skill.target == "place:5:0:64:4" for c in options.values())
    assert any(c and c.skill.operation == "REST" for c in options.values())
    assert "DEFER" in json.loads(prompt)["options"].values()
    if path := os.environ.get("RELAY_LOCATION_PROMPTS"):
        Path(path).write_text(json.dumps({"l2": request.prompt, "l2_fixture_response": response,
                                          "l1": prompt}, ensure_ascii=False, indent=2))
    feed(6, offer=False)
    cap.refresh_long_goals()
    assert not cap.long_goal_candidates()
    feed(7, pos=4, offer=False)
    cap.refresh_long_goals()
    assert not cap.long_goals.active_conditions()
    assert cap.long_goals.view()[0]["state"] == "COMPLETED"

    # Independent new cognition opportunity: persisted intent from an earlier
    # session cannot authorize this body's MOVE, but can motivate normal review.
    old_scope = ("old-session", 1, *scope)
    cap.long_goals.accept(LongGoalProposal("安全に戻れる休息地点を確かめたい", (
        LongGoalCondition("location", "home", cell=(0, 64, 4)),
    )), old_scope)
    feed(8, hunger=20)
    cap.refresh_long_goals()
    assert not cap.long_goal_candidates()
    review = cap.curiosity_question(LONG_GOAL_REVIEW)
    assert review is not None
    review_input = context.compile_question(review, Ref(p.self_id, p.session_id, "3" * 32, "4" * 32), 4096)
    assert review_input is not None
    assert any(c.kind == "location" for _, c in review_input.long_goal_options)
    assert json.loads(review_input.prompt)["long_goal_location_evidence"]
    if path := os.environ.get("RELAY_LOCATION_PROMPTS"):
        Path(path + ".review").write_text(review_input.prompt)
