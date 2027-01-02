"""A real Runtime QUESTION, selected inspection, and one exact observed test."""
import asyncio

import pytest

from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.memory import ExperienceScope, memory
from relay_v02.observations import InspectionAnchor, ObservedBlock
from relay_v02.plugins import Ref
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import CONFIGURED, OPEN, script
from test_v02_question_inspection import InspectBackend, ViewChild


class VerificationBody(ViewChild):
    def __init__(self, journal, missing=False):
        self.missing = missing
        super().__init__(journal, "move")

    async def send_clear_controls(self, key, *, witness):
        await super().send_clear_controls(key, witness=witness)
        if self.missing:
            self.objects = False


@pytest.mark.parametrize("mode,expected,status", [
    ("move", "trunk", "SUPPORTED"),
    ("move", "chest", "REFUTED"),
    ("missing", "trunk", "UNDETERMINED"),
    ("defer", "trunk", "UNTESTED"),
])
def test_typed_block_prediction_actual_selected_inspection(tmp_path, monkeypatch, mode, expected, status):
    root = tmp_path / "self"
    self_id = create(root, "慎重に見る。", [])
    journal = EffectJournal.create(root / "world.sqlite3", self_id)
    body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
    child = VerificationBody(journal, missing=mode == "missing")
    script(monkeypatch, child)
    backend = InspectBackend("defer" if mode == "defer" else "move")
    backend.result["result"]["hypotheses"][0]["check"]["expected_kind"] = expected

    async def scenario():
        stop, worker, session = await started(root, backend, body)
        seen_frames = []
        release_frames = session.perception.subscribe_frames(seen_frames.append)
        try:
            await until(lambda: any(r["skill_id"]=="QUESTION" for r in events(session,"RUN_ENDED")))
            question = next(r for r in events(session,"RUN_ENDED") if r["skill_id"]=="QUESTION")
            assert question["reason"] == "QUESTION_REGISTERED"
            assert question["inspection_offered"]
            if mode != "defer":
                await until(lambda: any(r["skill_id"]=="MOVE" for r in events(session,"RUN_ENDED")))
                move = next(r for r in events(session,"RUN_ENDED") if r["skill_id"]=="MOVE")
                assert move["reason"]=="OBSERVED_ARRIVAL" and journal.ready()
                verified=move["hypothesis_verification"]
                assert verified["question_id"]==question["question_id"] and verified["hypothesis_index"]==0
                assert verified["status"]==status
                assert child.sent==["start","stop"]
            else:
                await until(lambda: session.execution.defers==1)
                assert not child.sent
                from dataclasses import replace
                plan=session.execution.capability.goals["exploration:VERIFY:self"].inspection
                frame=session.perception.body_frame
                ref=Ref(frame.self_id,frame.session_id,"unexecuted-run","unexecuted-request")
                # A different ref, stale frame, other Session or different
                # anchor cannot consume the not-yet-tested hypothesis.
                assert session.memory.verify_inspection(question["question_id"],plan.anchor,ref,frame,
                    issued=frame.sequence,body_epoch=plan.anchor.body_epoch) is None
                spoof=replace(frame,sequence=frame.sequence+2,native_probe=ref.request_id+":after:0")
                assert session.memory.verify_inspection("missing-question",plan.anchor,ref,spoof,
                    issued=frame.sequence,body_epoch=plan.anchor.body_epoch) is None
                assert session.memory.verify_inspection(question["question_id"],plan.anchor,ref,
                    replace(spoof,session_id="other-session"),issued=frame.sequence,
                    body_epoch=plan.anchor.body_epoch) is None
                assert session.memory.verify_inspection(question["question_id"],
                    replace(plan.anchor,block=replace(plan.anchor.block,x=42)),ref,spoof,
                    issued=frame.sequence,body_epoch=plan.anchor.body_epoch) is None
            row = session.memory.inspect(question["question_id"])["payload"]
            hyp = row["result"]["hypotheses"][0]
            assert hyp["status"]==status
            assert "指定された同じ座標" in hyp["claim"]
            assert expected in hyp["prediction"]
            assert row["epistemic_status"]=="HYPOTHETICAL"
            if mode != "defer":
                assert hyp["evidence"]["observed_block"]==("oak_log" if mode!="missing" else None)
                assert hyp["evidence"]["observed_sequence"] > row["observation"]["input_sequence"]
                assert hyp["evidence"]["run_id"]==move["run_id"]
                raw=row["observation"]["block_prediction"]["anchor"]
                anchor=InspectionAnchor(raw["target"],tuple(raw["level_scope"]),raw["body_epoch"],ObservedBlock(**raw["block"]))
                terminal=next(f for f in seen_frames if f.sequence==hyp["evidence"]["observed_sequence"])
                ref=Ref(terminal.self_id,terminal.session_id,move["run_id"],move["request_id"])
                assert session.memory.verify_inspection(question["question_id"],anchor,ref,terminal,
                    issued=move["before_sequence"],body_epoch=anchor.body_epoch) is None
                if mode!="missing":
                    knowledge=session.memory.inspect(verified["knowledge_id"])
                    assert knowledge["kind"]=="KNOWLEDGE"
                    assert knowledge["payload"]["evidence"]["observed_block"]=="oak_log"
                    assert knowledge["payload"]["epistemic_status"]=="OBSERVED"
                    assert knowledge["payload"]["verification_status"]==status
                else:
                    assert verified["knowledge_id"] is None
            count=len(backend.selects)
            for _ in range(4):
                await session.perception.wait_through(child.emit("move",site=OPEN if mode=="defer" else None))
            assert len(child.sent)==(0 if mode=="defer" else 2)
            assert len(backend.selects)>=count
            return question["question_id"], row
        finally:
            release_frames()
            stop.set()
            await asyncio.wait_for(worker,4)
    question_id, before=asyncio.run(scenario())
    assert restore(root).self_id==self_id
    with memory(root,self_id) as restored:
        assert restored.inspect(question_id)["payload"]==before
        hyp = before["result"]["hypotheses"][0]
        scope = ExperienceScope(self_id,"reentry",1,"minecraft:overworld",2)
        historical = restored.related_verified_inspections(scope,before["observation"])
        if mode not in {"defer","missing"}:
            kid = f"{question_id}:block-prediction:0"
            assert restored.inspect(kid)["kind"]=="KNOWLEDGE"
            assert historical[0]["record_id"] == kid
            assert historical[0]["verification_status"] == hyp["status"]
            assert historical[0]["scope_relationship"] == "PAST_READING_CURRENT_CONDITIONS_UNVERIFIED"
            dreams = restored.dream_candidates("reentry",restore(root).generation)
            assert any(dict(row.verification).get("knowledge_id") == kid for row in dreams)
        else:
            assert not historical


@pytest.mark.parametrize("delta_mode", ["none", "add", "wrong-ref", "observed", "unknown-id", "wrong-lens", "modify", "stale-revision", "expired"])
def test_verification_fact_reused_in_later_actual_question_input(tmp_path, monkeypatch, delta_mode):
    import json

    from relay_v02.decision import CURIOSITY_GOAL
    from test_v02_c2_question import MODEL

    class FollowupBackend(InspectBackend):
        followup = False

        def _http(self, path, payload=None):
            if (path == "/v1/chat/completions" and "grammar" not in payload and len(self.requests) == 1):
                view=json.loads(payload["messages"][1]["content"])
                fact=view["retrieved_verification"]
                if delta_mode != "none":
                    operation=dict(op="ADD", text="以前、指定の座標で木の幹を確認した。",
                                   epistemic_status="REMEMBERED", lenses=["WORLD"])
                    if delta_mode=="observed":
                        operation["epistemic_status"]="OBSERVED"
                    elif delta_mode=="wrong-lens":
                        operation["lenses"]=["BODY"]
                    elif delta_mode=="unknown-id":
                        operation=dict(op="MODIFY",text=operation["text"],epistemic_status="REMEMBERED",
                                       id="00000000-0000-4000-8000-000000000000")
                    elif delta_mode=="modify":
                        operation=dict(op="MODIFY",text=operation["text"],epistemic_status="REMEMBERED",
                                       id=view["understanding"][0]["id"])
                    self.result["understanding_delta"]=dict(
                        knowledge_id="wrong" if delta_mode=="wrong-ref" else fact["record_id"], changes=[operation])
            if self.followup and path == "/v1/chat/completions" and "grammar" in payload:
                view=json.loads(payload["messages"][1]["content"])
                self.selects.append(view)
                chosen=next((k for k,v in view["options"].items() if isinstance(v,dict)
                             and v["goal_id"]==CURIOSITY_GOAL),
                            next(k for k,v in view["options"].items() if v=="DEFER"))
                self.followup=False
                self.result={"result":{"question":"次の観測と以前の確認は同じだろうか？","hypotheses":[]}}
                return {"model":MODEL,"choices":[{"finish_reason":"length","message":{"role":"assistant","content":chosen}}],
                        "usage":{"prompt_tokens":3,"completion_tokens":1}}
            return super()._http(path,payload)

    root=tmp_path/"self"
    self_id=create(root,"慎重に見る。",[])
    journal=EffectJournal.create(root/"world.sqlite3",self_id)
    child=VerificationBody(journal)
    body=LiveBody(CONFIGURED,journal=journal,operations=frozenset({"MOVE"}))
    script(monkeypatch,child)
    backend=FollowupBackend("move")
    backend.result["result"]["hypotheses"][0]["check"]["expected_kind"]="trunk"

    async def run():
        stop,worker,s=await started(root,backend,body)
        try:
            await until(lambda:any(e["skill_id"]=="MOVE" for e in events(s,"RUN_ENDED")))
            move=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]=="MOVE")
            verification=move["hypothesis_verification"]
            assert verification["status"]=="SUPPORTED"
            if delta_mode=="modify":
                from relay_v02.state import UnderstandingDelta
                understanding=s.execution.cognition.context.state.understanding
                understanding.apply_question(0, frozenset(), (
                    UnderstandingDelta("ADD","木の幹かもしれない。","INFERRED",("WORLD",)),),
                    dict(session_id=s.session_id, run_id=move["run_id"],request_id=move["request_id"],
                         opening_sequence=move["before_sequence"],
                         input_sequence=move["after_sequence"],knowledge_id=verification["knowledge_id"]))
            if delta_mode in {"stale-revision", "expired"}:
                # Hold just the second L2 response. Change the relevant
                # validation fact/revision after the actual final POST.
                backend.mode="hold"
            backend.followup=True
            child.water=True
            await s.perception.wait_through(child.emit("move",site=None))
            await until(lambda:len(backend.requests)==2)
            if delta_mode=="stale-revision":
                from relay_v02.state import UnderstandingDelta
                understanding=s.execution.cognition.context.state.understanding
                understanding.apply_think(0, frozenset(), (
                    UnderstandingDelta("ADD","別の理解。","INFERRED",("WORLD",)),),
                    dict(session_id=verification["question_id"],run_id=move["run_id"],
                         request_id=move["request_id"],speech_event=1))
                backend.release.set()
            elif delta_mode=="expired":
                child.objects=False
                await s.perception.wait_through(child.emit("move",site=None))
                backend.release.set()
            prompt=json.loads(backend.requests[-1]["messages"][1]["content"])
            fact=prompt["retrieved_verification"]
            assert fact["record_id"]==verification["knowledge_id"]
            assert fact["expected_kind"]=="trunk" and fact["observed_block"]=="oak_log"
            assert fact["epistemic_status"]=="REMEMBERED"
            await until(lambda:sum(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED"))==2)
            end=[e for e in events(s,"RUN_ENDED") if e["skill_id"]=="QUESTION"][-1]
            assert s.memory.inspect(end["question_id"])["payload"]["source"]["knowledge_refs"]==[fact["record_id"]]
            assert end["reason"]=="QUESTION_REGISTERED"
            assert end["understanding_update"]==("APPLIED" if delta_mode in {"add","modify"} else
                                                  "NONE" if delta_mode=="none" else
                                                  "REJECTED" if delta_mode in {"stale-revision","expired"} else "INVALID")
            if delta_mode in {"add","modify"}:
                entry=s.execution.cognition.context.state.understanding.entries[-1]
                assert entry["source"]=="THINK" and entry["lenses"]==["WORLD"]
                assert entry["refs"][0]["knowledge_id"]==fact["record_id"]
            return end
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
    end=asyncio.run(run())
    state=restore(root)
    assert state.understanding.revision == ({"add":1,"modify":2,"stale-revision":1}.get(delta_mode,0))
    if delta_mode in {"add","modify"}:
        assert state.understanding.entries[-1]["refs"][0]["request_id"]==end["request_id"]
