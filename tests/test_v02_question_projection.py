"""QUESTION-only projection and exact alias budget boundaries."""
import json
from types import SimpleNamespace

from relay_v02.action_learning import ActionProbe
from relay_v02.decision import REVIEW_MOVE_GOAL, ROUTE_REVIEW_GOAL, Goal
from relay_v02.long_goal import LongGoalCondition
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import Ref
from relay_v02.prerequisites import ProductionRule
from relay_v02.route_construction import RouteObstruction, TerrainChoice
from relay_v02.think import parse_question
from test_v02_quality_review_long_goal import compile_review, setup
from test_v02_sc12_selection import fixture


def route_fixture(tmp_path, *, crowded=True):
    cap, ctx = fixture(tmp_path, playable=False)
    cap.operations = frozenset(("DIG", "MOVE"))
    cap.question_enabled = True
    food = tuple(f"observed_food_{i:02d}" for i in range(32)) if crowded else ()
    def empty(*_args, **_kwargs):
        return ()
    cap.memory = SimpleNamespace(
        classified=lambda category: food if category == "Food" else (),
        action_verification_candidates=empty, verification_candidates=empty,
        recent_experience=empty, retrieve=empty, retrieve_historical=empty, retrieve_questions=empty,
    )
    p = cap.perception
    seq = p.sequence + 1
    route = RouteObstruction(("overworld", 1), (0, 64, 0), seq, reason="FOOT_CLEARANCE", heading=(1, 0))
    cells = ((1,64,0), (1,65,0), (0,64,1), (0,65,1))
    choices = tuple(TerrainChoice("DIG", "dig:"+str(i)*32, cell, "dirt", route)
                    for i, cell in enumerate(cells, 1))
    facts = (State("BodyHealth", 20), State("BodyHunger", 20), State("Threat", 0),
             State("Stationary", 1), State("HandReady", 1), State("NearbyReady", 1),
             State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0))
    assert p.receive(Frame(
        p.self_id,p.session_id,seq,seq,
        facts + tuple(State("Inventory", None if i==1 else 2 if i==0 else 0, name)
                      for i,name in enumerate(food)),
        observed_objects=ObservedObjects(*route.scope,
            (ObservedBlock(*cells[0],"dirt"),), (), adjacent_walls=tuple(ObservedBlock(*cell,"dirt") for cell in cells)),
        gather_offers=tuple(("DIG", choice.target) for choice in choices),
        gather_kinds=tuple((choice.target,"dirt") for choice in choices),
        terrain_choices=choices, route_obstruction=route,
        terrain_dig_refs=tuple(choice.target for choice in choices),
    ))
    cap.replace(Goal(ROUTE_REVIEW_GOAL, .15, "通路の条件を確認したい", seq, review=route))
    candidate = cap.curiosity_question(ROUTE_REVIEW_GOAL)
    assert candidate is not None
    ref = Ref(p.self_id,p.session_id,"route-question","route-request")
    return cap, ctx, candidate, ref


def measure_route(tmp_path, *, crowded=True, max_chars=2715):
    cap, ctx, candidate, ref = route_fixture(tmp_path, crowded=crowded)
    source = ctx.compile_question(candidate, ref, max_chars)
    data = json.loads(source.prompt)
    _, required = ctx._question_data(candidate)
    return dict(chars=len(source.prompt), mandatory_chars=len(ctx._think_text(required)),
                action=len(source.action_refs), next=len(source.next_goal_refs), long=len(source.long_goal_options),
                prompt=data)


def test_question_projection_preserves_exact_named_counts_and_other_profiles(tmp_path):
    cap, ctx, candidate, ref = route_fixture(tmp_path)
    full = cap.current(include_creation_offers=False)
    before = json.dumps(full, sort_keys=True)
    source = ctx.compile_question(candidate, ref, 4096)
    current = json.loads(source.prompt)["current"]
    assert current["food_inventory"] == full["food_inventory"]
    assert {tuple(row) for row in current["food_inventory"]} >= {
        ("observed_food_00",2), ("observed_food_01",None), ("observed_food_02",0)}
    assert all(name not in current for name,_ in full["food_inventory"])
    assert {k:v for k,v in full.items() if k not in dict(full["food_inventory"])} == current
    assert json.dumps(cap.current(include_creation_offers=False), sort_keys=True) == before
    assert "observed_food_01" in cap.current(include_creation_offers=False)
    assert json.loads(source.prompt)["soul"] == ctx.state.soul.text
    # Scope and typed candidate references are not changed by compression.
    assert source.action_refs and all(probe.scope==cap.motive_scope() for _,probe in source.action_refs)


def test_competing_options_fit_at_real_character_ceiling(tmp_path):
    cap, ctx, candidate, ref = route_fixture(tmp_path)
    source = ctx.compile_question(candidate, ref, 2715)
    data = json.loads(source.prompt)
    assert len(source.prompt) <= 2715 and source.action_refs and source.next_goal_refs and source.long_goal_options
    assert set(data["action_options"]) == set(dict(source.action_refs))
    assert set(data["next_goal_options"]) == set(dict(source.next_goal_refs))
    assert set(data["long_goal_options"]) == set(dict(source.long_goal_options))
    assert data["goal"]["review_evidence"]["reason"] == "FOOT_CLEARANCE"
    assert data["long_goal_terrain"]
    assert parse_question(source, json.dumps({"result":{
        "question":"Do we have a path?", "hypotheses":[],
        "intent":{"kind":"NEXT_GOAL","ref":"req:999"}}})) is None


def test_known_exact_test_can_yield_to_equally_pertinent_new_uncertainty(tmp_path):
    cap, ctx, _, _ = setup(tmp_path)
    scope = cap.motive_scope()
    probes = tuple(ActionProbe("ACQUIRE", f"drop:{i}", "bread", 1, scope) for i in range(3))
    cap.action_probes = lambda: probes
    cap.memory.known_action_probes = lambda _: frozenset(probes[:2])
    source = compile_review(cap, ctx)
    assert tuple(p for _,p in source.action_refs) == (probes[2], *probes[:2])
    assert json.loads(source.prompt)["purpose_progress"]["remeasure_tests"] == ["act:2", "act:3"]
    cap.memory.known_action_probes = lambda _: frozenset(probes)
    source = compile_review(cap, ctx)
    assert source.action_refs  # history does not forbid a real recheck


def test_long_goal_recipe_and_missing_ingredient_are_fitted_together(tmp_path):
    cap, ctx, _, _ = setup(tmp_path)
    from dataclasses import replace
    p = cap.perception
    previous = p.body_frame
    assert p.receive(replace(previous, sequence=p.sequence+1,
                             production_rules=(ProductionRule("fixture:bread","TABLE_CRAFT","bread",(("wheat",10),)),)))
    product = LongGoalCondition("inventory", "bread", 1)
    material = LongGoalCondition("inventory", "wheat", 1)
    cap.long_goal_options = lambda **_: (product, material)
    source = compile_review(cap, ctx)
    data = json.loads(source.prompt)
    assert dict(source.long_goal_options)["lg:1"] == product
    assert dict(source.long_goal_options)["lg:2"] == material
    assert data["long_goal_rules"][0]["ingredients"] == {"wheat":10}
    _, mandatory = ctx._question_data(cap.curiosity_question(REVIEW_MOVE_GOAL))
    # Below the needed recipe packet size, no dangling recipe or ingredient authority.
    source = compile_review(cap, ctx, max_chars=len(ctx._think_text(mandatory))+125)
    data = json.loads(source.prompt)
    assert not data.get("long_goal_rules")
    assert product not in dict(source.long_goal_options).values()


def test_revision_id_requires_its_actual_plan_context(tmp_path):
    cap, ctx, candidate, ref = route_fixture(tmp_path, crowded=False)
    source = ctx.compile_question(candidate, ref, 4096)
    alias = next(key for key, condition in source.long_goal_options if condition.kind == "terrain")
    answer = parse_question(source, json.dumps({"result":{
        "question":"Can this passage be widened?", "hypotheses":[],
        "long_goal":{"purpose":"Widen the passage","steps":[{"ref":alias}],"maintain":[]}
    }}))
    assert answer is not None and cap.offer_long_goal(answer)
    plan, = cap.long_goals.view()
    full = ctx.compile_question(candidate, ref, 4096)
    minimum = ctx.compile_question(candidate, ref, 4096, minimum=True)
    for fitted in (full, minimum):
        data = json.loads(fitted.prompt)
        assert fitted.long_goal_plan_ids == (plan["plan_id"],)
        assert data["long_goal_plans"] == [plan]
    _, mandatory = ctx._question_data(candidate)
    tight = ctx.compile_question(candidate, ref, len(ctx._think_text(mandatory))+50)
    data = json.loads(tight.prompt)
    assert not tight.long_goal_plan_ids
    assert "long_goal_plan_ids" not in data and "long_goal_plans" not in data
