"""Compact QUESTION continuity: same scope and typed purpose, no extra model output."""
import json
from dataclasses import replace

from relay_v02.action_learning import (
    ActionExperiment,
    ActionPrediction,
    ActionProbe,
    OutcomeWitness,
)
from relay_v02.llama_think import question_payload
from relay_v02.memory import ExperienceScope, memory
from relay_v02.plugins import Ref
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult, parse_question
from test_v02_will_schema import WILL_GOAL, choose_source, wire


def test_recent_will_keeps_purpose_and_reflection_optional(tmp_path):
    source = choose_source()
    # The opening is an actual typed recurrence, not a category assigned by the model.
    source = replace(source, prompt=json.dumps({"will_enabled": True, "goal": {
        "will_evidence": {"subject": "BodyHunger", "kind": "NEED"}}}))
    scope = ExperienceScope(source.ref.self_id, *source.long_goal_scope)
    context = {"will_evidence": {"subject": "BodyHunger", "kind": "NEED"}}
    result = parse_question(source, wire("拠点を作りたい"))
    assert result is not None
    with memory(tmp_path, source.ref.self_id, seed={}) as db:
        key = db.register_question(result)
        thought = db.recent_question_thought((key,), scope=scope, goal_id=WILL_GOAL, context=context)
        assert thought["proposed_purpose"] == "拠点を作りたい"
        assert thought["epistemic_status"] == "HYPOTHETICAL"
        assert db.recent_question_thought((key,), scope=replace(scope, body_epoch=9),
                                          goal_id=WILL_GOAL, context=context) is None
        assert db.recent_question_thought((key,), scope=scope, goal_id=WILL_GOAL,
                                          context={"will_evidence": {"kind": "NEED", "subject": "BodyHealth"}}) is None
        assert db.inspect(key)["payload"]["result"]["question"] == result.question
    updated = replace(source, prompt=json.dumps(dict(json.loads(source.prompt), recent_thought=thought)))
    instruction = question_payload(updated, model="fixture", max_tokens=256)["messages"][0]["content"]
    assert instruction.startswith("First consider what future condition")
    assert "not a fact or a grant" in instruction
    reflect = json.dumps({"result": {"question": "今はまだ判断できない", "hypotheses": [],
                                     "intent": {"kind": "REFLECT"}}})
    assert parse_question(updated, reflect) is not None
    assert parse_question(updated, wire("別の目的")) is not None


def test_actual_measurement_remains_distinct_and_historical(tmp_path):
    body_scope = ("self", "session", 0, ("overworld", 1))
    scope = ExperienceScope("self", "session", 0, "overworld", 1)
    probe = ActionProbe("MOVE", "walk-token", "route", 0, body_scope,
                        "ACTION_OBSERVED_OUTCOME", (0, 64, 1), "route-basis", (1, 0))
    source = QuestionInput(Ref("self", "session", "q1", "question"), "goal", 1, 4, "{}",
                           action_refs=(("act:1", probe),), long_goal_scope=("session", 0, "overworld", 1))
    prediction = ActionPrediction(0, probe, 1)
    reply = QuestionResult(source, "通れる？", (Hypothesis("通れる", "到着"),), action_prediction=prediction)
    with memory(tmp_path, "self", seed={}) as db:
        ident = db.register_question(reply)
        update = db.verify_action_experiment(ActionExperiment(ident, 4, prediction),
                                             Ref("self", "session", "action", "action-request"),
                                             OutcomeWitness(body_scope, 5, 6, 0),
                                             reason="DESTINATION_BLOCKED")
        assert update["status"] == "REFUTED"
        thought = db.recent_question_thought((ident,), scope=scope, goal_id="goal", context={})
        assert thought["hypothesis"]["status"] == "REFUTED"
        assert thought["historical_measurement"]["observed_outcome"] == "FAILED"
        assert thought["epistemic_status"] == "HYPOTHETICAL"
        assert db.inspect(update["knowledge_id"])["payload"]["epistemic_status"] == "OBSERVED"
        old = replace(reply, source=replace(source, ref=Ref("self", "session", "q2", "old")),
                      action_prediction=None)
        db.register_question(old, historical_reason="ROUTE_CHANGED")
        past = db.recent_question_thought(("old",), scope=scope, goal_id="goal", context={})
        assert past["historical_context"] == "ROUTE_CHANGED"
        assert "historical_measurement" not in past


def test_will_compiler_reads_settled_prior_thought_and_minimum_drops_it(tmp_path):
    from test_v02_long_goal_candidate import setup

    cap, ctx, feed = setup(tmp_path)
    with memory(tmp_path/"self", cap.perception.self_id) as db:
        cap.memory = db
        cap.question_enabled = True
        for hunger in (20, 10, 20, 10, 20):
            feed(hunger=hunger)
            cap.note_motive_frame(cap.perception.body_frame)
        candidate = cap.curiosity_question(WILL_GOAL)
        p = cap.perception
        initial = ctx.compile_question(candidate, Ref(p.self_id, p.session_id, "run", "first"), 10000)
        reply = parse_question(initial, wire("将来に備えたい"))
        assert reply is not None
        key = db.register_question(reply)
        ctx.state.continuity.record(p.session_id, "RUN_ENDED", "Execution",
                                    {"question_id": key, "question_goal": WILL_GOAL,
                                     "reason": "QUESTION_REGISTERED"})
        request = Ref(p.self_id, p.session_id, "next", "second")
        newer = ctx.compile_question(candidate, request, 10000)
        thought = json.loads(newer.prompt)["recent_thought"]
        assert thought["record_id"] == key and thought["proposed_purpose"] == "将来に備えたい"
        assert newer.long_goal_options
        assert "recent_thought" not in json.loads(ctx.compile_question(candidate, request, 10000,
                                                                       minimum=True).prompt)
        assert "recent_thought" not in json.loads(ctx.compile(4096)[0])
        reflect = json.dumps({"result": {"question": "条件を考え直す", "hypotheses": [],
                                         "intent": {"kind": "REFLECT"}}})
        next_id = db.register_question(parse_question(newer, reflect))
        assert db.inspect(next_id)["payload"]["source"]["prior_question_id"] == key


def test_related_review_reuses_prior_actual_refutation_after_new_sequences(tmp_path):
    from relay_v02.failure_review import FailureEvidence, Strategy, _Failure

    body_scope = ("self", "session", 0, ("overworld", 1))
    scope = ExperienceScope("self", "session", 0, "overworld", 1)
    strategy = Strategy(*body_scope, "search", "MOVE", ("frontier", 1, 2, 3, 1, 0, "prior", 10))
    view = FailureEvidence(strategy, _Failure(1, "DESTINATION_BLOCKED"), _Failure(3, "DESTINATION_BLOCKED"))
    probe = ActionProbe("MOVE", "walk-token", "route", 0, body_scope,
                        "ACTION_OBSERVED_OUTCOME", (0, 64, 1), "route-basis", (1, 0))
    source = QuestionInput(Ref("self", "session", "q1", "question"), "review", 3, 4, "{}",
                           review=view, action_refs=(("act:1", probe),),
                           long_goal_scope=("session", 0, "overworld", 1))
    prediction = ActionPrediction(0, probe, 1)
    reply = QuestionResult(source, "通れる？", (Hypothesis("通れる", "到着"),), action_prediction=prediction)
    current = replace(view, strategy=replace(strategy, recipe=("frontier", 1, 2, 3, 1, 0, "new", 11)),
                      first=_Failure(7, "DESTINATION_BLOCKED"), second=_Failure(8, "DESTINATION_NO_PROGRESS"))
    with memory(tmp_path, "self", seed={}) as db:
        key = db.register_question(reply)
        db.verify_action_experiment(ActionExperiment(key, 4, prediction),
                                    Ref("self", "session", "action", "action-request"),
                                    OutcomeWitness(body_scope, 5, 6, 0), reason="DESTINATION_BLOCKED")

        def retrieve(review, **kwargs):
            return db.recent_question_thought((key,), scope=scope, goal_id="review",
                                               context={"review_evidence": review.view()}, review=review, **kwargs)

        row = retrieve(current)
        assert row["hypothesis"]["status"] == "REFUTED"
        assert row["historical_measurement"]["observed_outcome"] == "FAILED"
        assert row["epistemic_status"] == "HYPOTHETICAL"
        assert retrieve(replace(current, strategy=replace(current.strategy,
            recipe=("frontier", 1, 2, 3, -1, 0, "new", 11)))) is None
        assert retrieve(replace(current, strategy=replace(current.strategy,
            recipe=("frontier", 4, 2, 3, 1, 0, "new", 11)))) is None
        assert retrieve(replace(current, strategy=replace(current.strategy, goal_id="other"))) is None
        assert db.recent_question_thought((key,), scope=scope, goal_id="review", context={}) is None
