"""Typed historical outcomes may inform a new location, not authorize it."""

import asyncio
import json
import os
from dataclasses import replace
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.action_learning import (
    ActionExperiment,
    ActionPrediction,
    ActionProbe,
    OutcomeWitness,
)
from relay_v02.decision import ROUTE_REVIEW_GOAL, Capability, Context, Schema, Skill
from relay_v02.execution import Action, Execution, Run
from relay_v02.llama_think import question_payload
from relay_v02.memory import ExperienceScope, memory
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import Ref
from relay_v02.route_construction import RouteObstruction, TerrainChoice
from relay_v02.state import Continuity, Soul, Understanding
from relay_v02.storage import create
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult, parse_question
from test_v02_a2 import until
from test_v02_action_learning_memory import EXPERIENCE_SCOPE, SCOPE
from test_v02_adjacent_wall_route_plan import WallChild
from test_v02_b1_stop import events, started
from test_v02_frontier_move_wire import TARGET
from test_v02_route_outcome_learning import OutcomeBackend


def holdout_context(scope, db, subject, cell, *, ready=True, understanding=None):
    """A separate observed scene using the actual Context/Capability pipeline."""
    level, native = scope.level, scope.native_epoch
    p = Perception(scope.self_id, scope.session_id)
    p.body_epoch = scope.body_epoch
    cap = Capability(p, db)
    cap.operations = frozenset({"MOVE", "DIG", "LOOK"})
    cap.question_enabled = True
    schema = Schema(cap.replace)
    cap.exploration = schema
    p.subscribe(schema.rules, schema.observe)
    anchor = (cell[0]-1, cell[1], cell[2])
    route = RouteObstruction((level, native), anchor, 1000)
    target = "dig:" + "d"*32
    block = ObservedBlock(*cell, subject)
    choices = (TerrainChoice("DIG", target, cell, subject, route),) if ready else ()
    facts = (State("BodyHealth", 20), State("BodyHunger", 17), State("Threat", 0),
             State("Stationary", 1), State("HandReady", 1 if ready else None),
             State("NearbyReady", 1), State("PositionX", anchor[0]),
             State("PositionY", anchor[1]), State("PositionZ", anchor[2]))
    frame = Frame(
        p.self_id, p.session_id, 1000, 1700000000000, facts,
        observed_objects=ObservedObjects(level, native, (), (), adjacent_walls=(block,)),
        route_obstruction=route, terrain_choices=choices,
        terrain_dig_refs=tuple(c.target for c in choices),
        gather_offers=tuple((c.operation,c.target) for c in choices),
        gather_kinds=tuple((c.target,c.block) for c in choices),
    )
    assert p.receive(frame)
    cap.refresh_route_construction()
    candidate = cap.curiosity_question(ROUTE_REVIEW_GOAL)
    assert candidate is not None
    state = SimpleNamespace(soul=Soul("慎重に探索する。"), understanding=understanding or Understanding.initial(()),
                            continuity=Continuity())
    ctx = Context(state,cap)
    ref = Ref(p.self_id,p.session_id,str(uuid4()),str(uuid4()))
    source = ctx.compile_question(candidate,ref,6144)
    assert source is not None
    return ctx, candidate, source


def capture(name, ctx, source):
    path = os.getenv("LEARNING_ANALOGY_CAPTURE")
    if not path:
        return
    compiled = ctx.compile(4096)
    packet = question_payload(source, model="fixture", max_tokens=256)
    if compiled:
        prompt, options, _ = compiled
        packet["ordinary_l1"] = dict(prompt=json.loads(prompt), identifiers=list(options))
    Path(path).mkdir(parents=True, exist_ok=True)
    Path(path,name+".json").write_text(json.dumps(packet,ensure_ascii=False,indent=2)+"\n")


def test_actual_runtime_training_and_heldout_condition(tmp_path,monkeypatch):
    async def run():
        root = tmp_path/"self"
        journal = EffectJournal.create(root/"world.sqlite3",create(root,"慎重に探索する。",[]))
        child = WallChild(journal,"normal")
        async def launch(*_args,**_kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
        monkeypatch.setattr(v02_move,"monotonic_ns",count(1_000_000_000,220_000_000).__next__)
        body = LiveBody(child.started.config,journal=journal,operations=frozenset({"MOVE","LOOK","DIG"}))
        backend=OutcomeBackend("normal")
        stop,worker,session=await started(root,backend,body)
        backend.session=session
        try:
            result=await session.execution.action.run(Skill("MOVE","MOVE","StepOpen",TARGET),session.execution._ref())
            assert result.reason=="DESTINATION_BLOCKED"
            await until(lambda:any(e["skill_id"]=="DIG" for e in events(session,"RUN_ENDED")))
            event=next(e for e in events(session,"RUN_ENDED") if e["skill_id"]=="DIG")
            knowledge_id=event["hypothesis_verification"]["knowledge_id"]
            db=session.execution.capability.memory
            measured=db.inspect(knowledge_id)["payload"]["evidence"]
            scope=ExperienceScope(measured["self_id"],measured["session_id"],measured["body_epoch"],
                                  measured["level"],measured["native_epoch"])
            held=(measured["action_cell"][0]+20,*measured["action_cell"][1:])
            subject=measured["subject"]
            (tmp_path/"unlearned").mkdir()
            with memory(tmp_path/"unlearned",scope.self_id,seed={}) as unlearned:
                oldctx,_,old=holdout_context(scope,unlearned,subject,held)
                capture("before-positive",oldctx,old)
                # Blinded independent proxy, not a scripted model claim.
                before_answer = {"result":{"intent":{"kind":"TEST","hypothesis_index":0,
                    "check":{"kind":"ACT_OBSERVE","action_ref":"act:1","expected_outcome":"SUCCESS"}},
                    "question":"目の前の土を取り除き、経路を再検討できる状態にできるだろうか？",
                    "hypotheses":[{"claim":"現在観測している土ブロックはDIGで除去できる可能性がある。",
                                   "prediction":"座標(21,64,2)の土に対するDIGがSUCCESSとなる。"}]}}
                before_result = parse_question(old,json.dumps(before_answer,ensure_ascii=False))
                assert before_result.action_prediction is not None
                unlearned.register_question(before_result)
                assert oldctx.capability.offer_action_experiment(before_result)
                capture("before-after-test-goal",oldctx,old)
            newctx,_,new=holdout_context(scope,db,subject,held)
            capture("after-positive",newctx,new)
            assert not old.knowledge_refs
            assert new.knowledge_refs==(knowledge_id,)
            assert new.analogy_ref is not None
            prior=json.loads(new.prompt)["retrieved_verification"]
            assert prior["operation"]=="DIG" and prior["observed_outcome"]=="SUCCESS"
            assert tuple(prior["action_cell"])!=held and tuple(prior["related_cell"])==held
            assert prior["evidence_scope"]=="HISTORICAL_ANALOGY_CURRENT_OUTCOME_UNVERIFIED"
            assert old.action_refs==new.action_refs
            assert old.next_goal_refs==new.next_goal_refs and old.long_goal_options==new.long_goal_options
            assert all(row.operation=="DIG" for _,row in new.action_refs)
            assert all(row.operation=="DIG" for _,row in new.next_goal_refs)
            # No learned memory can create a missing body qualification.
            negctx,_,neg=holdout_context(scope,db,subject,held,ready=False)
            capture("after-negative",negctx,neg)
            assert not neg.action_refs and not neg.next_goal_refs and not neg.knowledge_refs
            assert not neg.long_goal_options
            mismatchctx,_,mismatch=holdout_context(scope,db,"stone" if subject!="stone" else "dirt",held)
            assert not mismatch.knowledge_refs and mismatch.action_refs
            capture("after-other-material",mismatchctx,mismatch)
            assert not holdout_context(replace(scope,native_epoch=scope.native_epoch+1),db,subject,held)[2].knowledge_refs
            assert not holdout_context(replace(scope,session_id="other-session"),db,subject,held)[2].knowledge_refs
            # Conditional inference is permitted only for the actually offered
            # prior fact; a fresh qualified physical probe is still required.
            source_probe=new.analogy_ref[1]
            assert db.action_analogy_knowledge(knowledge_id,scope,source_probe,newctx.capability.action_probes())==prior
            assert db.action_analogy_knowledge(knowledge_id,scope,source_probe,negctx.capability.action_probes()) is None
            # Blinded proxy selected NEXT_GOAL after learning rather than
            # re-testing. Only the dynamic record ID and measured timestamp
            # are rebound mechanically to this equivalent Runtime rerun.
            reply={"result":{"intent":{"kind":"NEXT_GOAL","ref":"req:1"},
                            "question":"以前と同様に土を取り除けば、この場所でも経路を再検討できるだろうか？",
                            "hypotheses":[{"claim":"過去に成功した土の除去は、現在の類似した条件でも有効かもしれない。",
                                           "prediction":"座標(21,64,2)の土に対するDIGがSUCCESSとなる。通行可能かどうかは別途確認が必要。"}]},
                   "understanding_delta":{"knowledge_id":knowledge_id,"changes":[{
                     "op":"ADD","lenses":["WORLD"],"epistemic_status":"INFERRED",
                     "text":f"{measured['observed_at']}の観測では(1,64,2)の土のDIGに成功した。類似する条件では土の除去を検討できるが、現在の(21,64,2)での除去結果と通行可能性は未確認。"}]}}
            parsed=parse_question(new,json.dumps(reply,ensure_ascii=False))
            assert parsed.delta_status=="PROPOSED" and parsed.next_goal is not None
            run = Run(new.ref,{})
            execution = Execution(newctx.capability,SimpleNamespace(context=newctx),
                                  Action(None,newctx.capability),newctx.state.continuity)
            db.register_question(parsed)
            execution._apply_question_understanding(run,parsed)
            assert run.detail["understanding_update"]=="APPLIED"
            assert newctx.capability.offer_requirement(parsed)
            capture("after-next-goal",newctx,new)
            # Persisted conditional text and provenance survive the existing
            # Understanding storage format; no second retrieval in L1.
            learned = Understanding.restore(json.loads(json.dumps(newctx.state.understanding.export())))
            assert learned.entries[0]["epistemic_status"]=="INFERRED"
            new_session = replace(scope,session_id=str(uuid4()))
            restoredctx,_,restored = holdout_context(new_session,db,subject,held,understanding=learned)
            assert not restored.knowledge_refs and restored.analogy_ref is None
            replayed = json.loads(restored.prompt)["prior_verified_measurements"]
            assert [row["record_id"] for row in replayed] == [knowledge_id]
            assert replayed[0]["verification_status"] == "SUPPORTED"
            assert replayed[0]["scope_relationship"] == "PAST_BODY_OR_SESSION_CURRENT_UNVERIFIED"
            assert not restored.knowledge_refs
            assert restored.prior_verified_measurement_refs == (knowledge_id,)
            followup = parse_question(restored,json.dumps({"result":{"question":"現在も同じ？","hypotheses":[]}}))
            db.register_question(followup)
            assert db.inspect(restored.ref.request_id)["payload"]["source"]["prior_verified_measurement_refs"] == [knowledge_id]
            notes = json.loads(restored.prompt)["related_understanding"]
            assert notes[0]["id"]==learned.entries[0]["id"] and notes[0]["scope_relationship"]=="HISTORICAL_CURRENT_CONDITIONS_UNVERIFIED"
            assert not restored.presented_ids
            capture("after-reconnect-historical-note",restoredctx,restored)
            no_current_probe = json.loads(holdout_context(new_session,db,subject,held,
                ready=False,understanding=learned)[2].prompt)
            assert "related_understanding" not in no_current_probe
            assert "prior_verified_measurements" not in no_current_probe
            # Reject claiming OBSERVED from remembered analogy.
            reply["understanding_delta"]["changes"][0]["epistemic_status"]="OBSERVED"
            assert parse_question(new,json.dumps(reply)).delta_status=="INVALID"
            assert child.applied and not any(e["skill_id"]=="MOVE" and e["outcome"]=="SUCCESS"
                                           for e in events(session,"RUN_ENDED"))
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(run())


@pytest.mark.parametrize("actual", [0,1])
def test_route_analogy_never_matches_different_basis_or_scope(tmp_path,actual):
    probe=ActionProbe("MOVE","frontier:1:16","route",0,SCOPE,"ACTION_OBSERVED_OUTCOME",
                      (1,64,2),"basis",(1,0))
    with memory(tmp_path,"self",seed={}) as db:
        source=QuestionInput(Ref(*SCOPE[:2],"q-run","q-ref"),"goal",1,4,"{}",action_refs=(("act:1",probe),))
        reply=QuestionResult(source,"行ける？",(Hypothesis("行ける","MOVEで確認"),),
                             action_prediction=ActionPrediction(0,probe,1))
        identifier=db.register_question(reply)
        fact=db.verify_action_experiment(ActionExperiment(identifier,4,reply.action_prediction),
             Ref(*SCOPE[:2],"run","request"),OutcomeWitness(SCOPE,5,7,actual),
             reason="DESTINATION_ARRIVED" if actual else "DESTINATION_BLOCKED")
        same=replace(probe,cell=(21,64,2),target="frontier:2:16")
        found=db.action_analogy_candidates(EXPERIENCE_SCOPE,(same,))
        assert found[0][0]["record_id"]==fact["knowledge_id"]
        assert found[0][0]["observed_outcome"]==("SUCCESS" if actual else "FAILED")
        for contrasting in (replace(same,basis="different"),replace(same,heading=(0,1)),
                            replace(same,scope=(*SCOPE[:3],("minecraft:overworld",2))),probe):
            assert not db.action_analogy_candidates(EXPERIENCE_SCOPE,(contrasting,))
