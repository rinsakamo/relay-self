"""Verified effects guide an existing QUESTION and natural sleeping DREAM."""

import asyncio
import json
from dataclasses import replace
from uuid import uuid4

from relay_v02.action_learning import ActionExperiment, ActionPrediction, ActionProbe, ActionWitness
from relay_v02.memory import _RELATED_VERIFICATION_QUERY, ExperienceScope, memory
from relay_v02.plugins import Ref
from relay_v02.storage import create, restore
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult, parse_question
from test_v02_dream_experience_memory import SCOPE, event
from test_v02_dream_experience_runtime import run_sleep
from test_v02_quality_review_long_goal import compile_review, setup


def measured(db, scope, subject, label, *, actual, sequence=1, physical_target=None):
    history = (scope.self_id, scope.session_id, scope.body_epoch, (scope.level, scope.native_epoch))
    probe = ActionProbe("ACQUIRE", physical_target or f"drop:{label}", subject, 1, history)
    prediction = ActionPrediction(0,probe,2)
    source = QuestionInput(Ref(scope.self_id,scope.session_id,f"think:{label}",f"question:{label}"),
                           "goal",1,sequence,"{}",action_refs=(("act:1",probe),))
    db.register_question(QuestionResult(source,"増える？",(Hypothesis("増えるかも","観測する"),),
                                        action_prediction=prediction))
    ref = Ref(scope.self_id,scope.session_id,f"run:{label}",f"request:{label}")
    link = db.verify_action_experiment(ActionExperiment(source.ref.request_id,sequence,prediction),ref,
                                       ActionWitness(history,sequence,sequence+1,sequence+2,1,actual),
                                       reason="OBSERVED_PICKUP")
    assert link is not None
    observed = event(scope, skill="PICKUP", reason="OBSERVED_PICKUP", target=probe.target,
                     at=f"2027-01-02T00:00:{sequence:02d}+00:00",
                     evidence={"before":sequence+1,"ack":None,"after":sequence+2})
    observed["payload"].update(run_id=ref.run_id, request_id=ref.request_id,
                               ordinary_hypothesis_verification=[link])
    db._store(observed,scope)
    return link, f"{scope.session_id}:{observed['event_id']}"


def test_related_verified_measurement_before_surplus_question_options(tmp_path):
    cap, ctx, _, _ = setup(tmp_path)
    scope = ExperienceScope(*cap.motive_scope()[:3], *cap.motive_scope()[3])
    probes = tuple(ActionProbe("ACQUIRE",f"drop:{kind}",kind,1,cap.motive_scope())
                   for kind in ("stone","bread"))
    cap.action_probes = lambda: probes
    with memory(tmp_path,scope.self_id,seed={"bread":"Food","stone":"Material"}) as db:
        cap.memory = db
        old = compile_review(cap,ctx,max_chars=4096)
        assert not old.knowledge_refs
        support,_ = measured(db,scope,"bread","support",actual=3,sequence=1)
        refute,_ = measured(db,scope,"bread","refute",actual=2,sequence=4)
        measured(db,scope,"stone","unrelated",actual=3,sequence=7)
        source = compile_review(cap,ctx,max_chars=4096)
        payload = json.loads(source.prompt)
        assert len(source.prompt) <= 4096
        assert source.knowledge_refs == (refute["knowledge_id"],)
        assert payload["retrieved_verification"]["subject"] == "bread"
        assert payload["retrieved_verification"]["verification_status"] == "REFUTED"
        assert all(row in probes for _,row in source.action_refs)
        # The existing write contract is unchanged: only the offered ID may
        # support a conditional inference, and the opposite case stays read-only.
        response = {"result":{"question":"不足を補えるか？","hypotheses":[]},
                    "understanding_delta":{"knowledge_id":refute["knowledge_id"],"changes":[
                        {"op":"ADD","lenses":["WORLD"],"epistemic_status":"INFERRED",
                         "text":"過去の回収で期待した2個ではなく1個増えた。現在の増加量は未確認。"}]}}
        assert parse_question(source,json.dumps(response)).delta_status == "PROPOSED"
        response["understanding_delta"]["knowledge_id"] = support["knowledge_id"]
        assert parse_question(source,json.dumps(response)).delta_status == "INVALID"
        assert "internal" not in payload.get("external_knowledge", ())
        plan = db._db.execute("EXPLAIN QUERY PLAN "+_RELATED_VERIFICATION_QUERY,
                              (scope.self_id,scope.level,"ACTION_INVENTORY_DELTA","ACQUIRE","bread")).fetchall()
        assert any("SEARCH" in row[-1] and "related_verification_recent" in row[-1] for row in plan),plan
        assert not any("SCAN" in row[-1] or "TEMP B-TREE" in row[-1] for row in plan),plan


def test_dream_support_refutation_not_hidden_by_failures(tmp_path,monkeypatch):
    async def scenario():
        root=tmp_path/"self"
        identity=create(root,"経験から成長したい。",[])
        scope=replace(SCOPE,self_id=identity,session_id=str(uuid4()))
        with memory(root,identity) as db:
            support,first=measured(db,scope,"wheat","support",actual=3,sequence=10)
            refute,second=measured(db,scope,"wheat","refute",actual=2,sequence=20)
            for _ in range(12):
                db._store(event(scope,outcome="FAILED",reason="DESTINATION_BLOCKED",
                                at="2027-01-01T00:00:00+00:00"),scope)
            assert [row.record_id for row in db.dream_candidates("review",0)] == [second,first]
            before={ident:db.inspect(ident) for ident in (first,second,support["knowledge_id"],refute["knowledge_id"])}
            db.commit()
        result=await run_sleep(root,monkeypatch,tmp_path/"review-wire.json","normal",
            {"result":{"evaluated_ids":[],"evaluated_experience_refs":["exp:1","exp:2"],
                       "changes":[{"op":"ADD","text":"同じ種類の回収でも増加量は異なった。現在の条件と結果は未確認。",
                                   "epistemic_status":"INFERRED","lenses":["WORLD"]}]}})
        prompt=json.loads(result["requests"][0]["messages"][1]["content"])
        assert prompt["evidence_comparison"]["applicability"] == "CONDITIONS_NOT_PROVEN_EQUIVALENT"
        assert {row["verification"]["verification_status"] for row in prompt["experiences"].values()} == {
            "REFUTED","SUPPORTED"}
        assert result["ends"][0]["reason"] == "DREAM_REVIEWED"
        note,=restore(root).understanding.entries
        assert note["epistemic_status"] == "INFERRED"
        assert set(note["refs"][0]["experience_ids"]) == {first,second}
        with memory(root,identity) as db:
            assert {ident:db.inspect(ident) for ident in before} == before
    asyncio.run(scenario())


def test_older_verified_measurements_remain_read_only_and_relevant(tmp_path):
    with memory(tmp_path,SCOPE.self_id,seed={}) as db:
        yes,_=measured(db,SCOPE,"wheat","support",actual=3,sequence=1)
        no,_=measured(db,SCOPE,"wheat","refute",actual=2,sequence=4)
        scope=replace(SCOPE,session_id="new")
        probe=ActionProbe("ACQUIRE","drop:new","wheat",1,
                          (scope.self_id,scope.session_id,scope.body_epoch,(scope.level,scope.native_epoch)))
        rows=db.related_verified_actions(scope,(probe,))
        assert {row["record_id"] for row in rows} == {yes["knowledge_id"],no["knowledge_id"]}
        assert all(row["scope_relationship"] == "PAST_BODY_OR_SESSION_CURRENT_UNVERIFIED" for row in rows)
        assert not db.action_verification_candidates(scope,(("ACQUIRE","wheat"),))
        assert not db.related_verified_actions(scope,(replace(probe,subject="carrot"),))
        assert not db.related_verified_actions(scope,(replace(probe,scope=(*probe.scope[:3],("other:world",1))),))
        # A broken provenance link cannot be used as a measured historical fact.
        db._db.execute("DELETE FROM records WHERE id=?",(yes["question_id"],))
        assert [x["record_id"] for x in db.related_verified_actions(scope,(probe,))] == [no["knowledge_id"]]
