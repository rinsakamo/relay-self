"""Persistence, attribution and reconsideration use existing CPU boundaries."""
import json
from types import SimpleNamespace
from uuid import uuid4

from relay_v02.decision import LONG_GOAL_REVIEW
from relay_v02.long_goal import LongGoalCondition, LongGoalProposal
from relay_v02.memory import memory
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import Ref
from relay_v02.prerequisites import CarriedStock, ProductionRule
from relay_v02.storage import create, restore
from relay_v02.think import QuestionInput, parse_question
from test_v02_long_goal_candidate import setup


def test_actual_savepoint_and_historical_memory_have_no_automatic_authority(tmp_path):
    root = tmp_path / "self"
    create(root, "作りたい。", [])
    state = restore(root)
    session = str(uuid4())
    scope = (session, 0, "overworld", 1)
    condition = LongGoalCondition("inventory", "oak_log", 1)
    proposal = LongGoalProposal("工具を作る", (LongGoalCondition("inventory", "oak_log", 5),))
    plan_id = state.long_goals.accept(proposal, scope)
    assert plan_id
    assert state.long_goals.observe(
        Frame(state.self_id, session, 1, 1, (State("Inventory", 1, "oak_log"),)), scope
    )
    ref = Ref(state.self_id, session, str(uuid4()), str(uuid4()))
    prompt = json.dumps({"long_goal_options":{"lg:1":condition.view()},"long_goal_plan_ids":[]})
    source = QuestionInput(ref, "acquisition:KEEP_FOOD:self", 1, 1, prompt,
                         long_goal_options=(("lg:1",condition),), long_goal_scope=scope)
    raw = json.dumps({"result":{"question":"木材を準備したい","hypotheses":[],
                              "long_goal":{"purpose":"工具を作る","steps":[{"ref":"lg:1","count":5}],"maintain":[]}}})
    accepted = parse_question(source, raw)
    assert accepted is not None and accepted.long_goal == proposal
    with memory(root, state.self_id) as db:
        key = db.register_question(accepted, historical_reason="NEED_CHANGED")
        state.save(db,state.snapshot())
    reopened = restore(root)
    assert reopened.long_goals.view()[0]["plan_id"] == plan_id
    assert reopened.long_goals.view()[0]["state"] == "REVIEW_REQUIRED"
    assert not reopened.long_goals.active_conditions()
    with memory(root,state.self_id) as db:
        record = db.inspect(key)["payload"]
        assert record["epistemic_status"] == "HYPOTHETICAL"
        assert record["observation"]["proposed_long_goal"] == proposal.view()


def test_fresh_material_loss_opens_one_ordinary_question_not_timer(tmp_path):
    cap, ctx, feed = setup(tmp_path)
    cap.question_enabled = True
    feed(stock=1)
    plan = LongGoalProposal("木材", (LongGoalCondition("inventory","oak_log",2),
                                      LongGoalCondition("inventory","oak_planks",8)))
    cap.long_goals.accept(plan, cap.long_goal_scope())
    feed(stock=1)
    assert cap.long_goals.view()[0]["index"] == 1
    p = cap.perception

    def lost():
        seq = p.sequence + 1
        assert p.receive(Frame(p.self_id,p.session_id,seq,seq,(
            State("BodyHealth",20),State("BodyHunger",20),State("Stationary",1),
            State("Threat",0),State("HandReady",1),State("NearbyReady",1),
            State("CraftReady",0),State("Inventory",0,"oak_log"),State("Inventory",0,"oak_planks"),
            State("Inventory",1,"bread"),
        ), observed_objects=ObservedObjects("overworld",1,(ObservedBlock(0,64,1,"oak_log"),),()),
           carried_stock=CarriedStock((("bread",1),)),
           production_rules=(ProductionRule("craft:oak_planks","CRAFT","oak_planks",(("oak_log",1),),4),)))
        return cap.refresh_long_goals()
    assert lost()
    question = cap.curiosity_question(LONG_GOAL_REVIEW)
    assert question is not None
    assert any(c is not None and c.goal_id == LONG_GOAL_REVIEW for c in ctx.compile(4096)[1].values())
    prior = cap.goals[LONG_GOAL_REVIEW].sequence
    assert not lost()
    assert cap.goals[LONG_GOAL_REVIEW].sequence == prior
    cap.finish_question(question)
    assert not lost() and cap.curiosity_question(LONG_GOAL_REVIEW) is None


def test_settled_long_condition_failure_reconsiders_but_defer_and_unknown_do_not(tmp_path):
    cap, _, feed = setup(tmp_path)
    cap.question_enabled = True
    feed(stock=1)
    current = LongGoalCondition("inventory","oak_planks",8)
    pid = cap.long_goals.accept(LongGoalProposal("木材を作る",(current,)),cap.long_goal_scope())
    feed(stock=1)
    candidate=next(c for c in cap.long_goal_candidates() if c.skill.operation=="CRAFT")
    for outcome,reason in ((None,"STALE_TARGET"),("UNKNOWN","HOLD")):
        cap.completed_long_goal(candidate,SimpleNamespace(outcome=outcome,reason=reason,terminal_observed=False))
        assert cap.long_goals.view()[0]["state"]=="ACTIVE"
    cap.completed_long_goal(candidate,SimpleNamespace(outcome="FAILED",reason="OBSERVED_FAILED",terminal_observed=True))
    assert cap.long_goals.view()[0]["plan_id"] == pid
    assert cap.long_goals.view()[0]["state"] == "REVIEW_REQUIRED"
    assert not cap.long_goals.active_conditions()
    assert cap.curiosity_question(LONG_GOAL_REVIEW) is not None
