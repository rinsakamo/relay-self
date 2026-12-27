"""Diagnostic: sealed exact Runtime, same positively sampled cell across unrelated questions."""
import asyncio
import json
from dataclasses import replace

from adapters.mineflayer.python_protocol import MineflayerEntityFact, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import CONFIGURED, script
from test_v02_c2_question import MODEL
from test_v02_question_inspection import InspectBackend
from test_v02_typed_block_verification import VerificationBody


class Child(VerificationBody):
    kind=None
    async def receive(self):
        row=await super().receive()
        if isinstance(row,MineflayerObservation) and self.kind:
            sample=row.snapshot
            mob=MineflayerEntityFact(42,self.kind,"mob",1,replace(sample.position,x=sample.position.x+1))
            return replace(row,snapshot=replace(sample,nearby_entities=(mob,),footing=None,
                nearby_entities_coverage=replace(sample.nearby_entities_coverage,candidate_count=1)))
        return row

class Backend(InspectBackend):
    followup=False
    def _http(self,path,payload=None):
        if self.followup and path=="/v1/chat/completions":
            view=json.loads(payload["messages"][1]["content"])
            if "grammar" in payload:
                self.selects.append(view)
                chosen=next((k for k,v in view["options"].items() if isinstance(v,dict)
                             and v["skill"]["skill_id"]=="QUESTION"),
                            next(k for k,v in view["options"].items() if v=="DEFER"))
                return {"model":MODEL,"choices":[{"finish_reason":"length","message":{"role":"assistant","content":chosen}}],
                        "usage":{"prompt_tokens":3,"completion_tokens":1}}
            self.result={"result":{"question":"新しい対象を調べたい。","hypotheses":[]}}
            fact=view.get("retrieved_verification")
            if fact:
                self.result["understanding_delta"]={"knowledge_id":fact["record_id"],"changes":[{
                    "op":"ADD","text":"以前この座標で木の幹を確認した。",
                    "epistemic_status":"REMEMBERED","lenses":["WORLD"]}]}
        return super()._http(path,payload)

def test_recall_window_and_duplicate(tmp_path,monkeypatch):
    root=tmp_path/"self"
    sid=create(root,"慎重に見る。",[])
    journal=EffectJournal.create(root/"world.sqlite3",sid)
    body=LiveBody(CONFIGURED,journal=journal,operations=frozenset({"MOVE"}))
    child=Child(journal)
    script(monkeypatch,child)
    backend=Backend("move")
    backend.result["result"]["hypotheses"][0]["check"]["expected_kind"]="trunk"

    async def run():
        stop,worker,s=await started(root,backend,body)
        try:
            await until(lambda:any(e["skill_id"]=="MOVE" for e in events(s,"RUN_ENDED")))
            move=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]=="MOVE")
            kid=move["hypothesis_verification"]["knowledge_id"]
            verify_seq=move["after_sequence"]
            backend.followup=True
            observations=[]
            for kind in ("pig","cow","sheep","horse","chicken","rabbit"):
                count=sum(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED"))
                child.kind=kind
                await s.perception.wait_through(child.emit("move",site=None))
                await until(lambda:sum(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED"))>count)
                request=json.loads(backend.requests[-1]["messages"][1]["content"])
                terminal=[e for e in events(s,"RUN_ENDED") if e["skill_id"]=="QUESTION"][-1]
                entries=s.execution.cognition.context.state.understanding.entries
                fact=request.get("retrieved_verification")
                observations.append(dict(mob=kind,seq=s.perception.body_sequence,
                    same_cell=any(tuple(b.key[:3])==(1,65,2) for b in s.perception.body_frame.observed_objects.blocks),
                    knowledge=bool(fact and fact["record_id"]==kid),update=terminal["understanding_update"],
                    entries=len(entries),presented=len(request.get("understanding",[]))))
            print(json.dumps({"verification_seq":verify_seq,"record_id":kid,"history":observations},ensure_ascii=False))
            assert [row["knowledge"] for row in observations]==[True]*6
            assert all(row["same_cell"] for row in observations)
            assert [row["update"] for row in observations]==["APPLIED"]+["UNCHANGED"]*5
            from relay_v02.memory import attributed_scope
            scope=attributed_scope(s.perception,s.execution.capability.motive_scope())
            params=(scope.session_id,scope.body_epoch,scope.level,scope.native_epoch,1,65,2)
            plan=[r[-1] for r in s.memory._db.execute("EXPLAIN QUERY PLAN "+s.memory._verification_query(),params)]
            assert any("SEARCH" in row and "verification_scope_cell_recent" in row for row in plan)
            assert not any("SCAN" in row or "TEMP B-TREE" in row for row in plan)
            print("QUERY PLAN",plan)
            assert [row["entries"] for row in observations]==[1]*6
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
    asyncio.run(run())
    assert restore(root).understanding.revision==1

def test_restart_preserves_but_does_not_resurrect_verification(tmp_path,monkeypatch):
    from relay_v02.memory import attributed_scope
    root=tmp_path/"self"
    sid=create(root,"慎重に見る。",[])
    journal=EffectJournal.create(root/"world.sqlite3",sid)
    async def run():
        body=LiveBody(CONFIGURED,journal=journal,operations=frozenset({"MOVE"}))
        child=Child(journal)
        script(monkeypatch,child)
        backend=Backend("move")
        backend.result["result"]["hypotheses"][0]["check"]["expected_kind"]="trunk"
        stop,worker,s=await started(root,backend,body)
        try:
            await until(lambda:any(e["skill_id"]=="MOVE" for e in events(s,"RUN_ENDED")))
            move=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]=="MOVE")
            kid=move["hypothesis_verification"]["knowledge_id"]
            assert s.memory.inspect(kid)["kind"]=="KNOWLEDGE"
            prior_session=s.session_id
            scope=attributed_scope(s.perception,s.execution.capability.motive_scope())
            assert s.memory.verification_knowledge(kid,scope,s.perception.body_frame.observed_objects)
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
        # New Self Runtime session, same saved files, synthetic Native sends exact same cell.
        b2=LiveBody(CONFIGURED,journal=journal,operations=frozenset({"MOVE"}))
        c2=Child(journal)
        script(monkeypatch,c2)
        m2=Backend("move")
        m2.followup=True
        stop,worker,s=await started(root,m2,b2)
        try:
            assert s.session_id!=prior_session
            await until(lambda:any(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED")))
            c2.kind="pig"
            await s.perception.wait_through(c2.emit("move",site=None))
            await until(lambda:sum(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED"))==2)
            p=json.loads(m2.requests[-1]["messages"][1]["content"])
            frame=s.perception.body_frame
            scope=attributed_scope(s.perception,s.execution.capability.motive_scope())
            same_cell=any(tuple(b.key[:3])==(1,65,2) for b in frame.observed_objects.blocks)
            prior_present=s.memory.inspect(kid)["kind"]=="KNOWLEDGE"
            ref=s.memory.verification_knowledge(kid,scope,frame.observed_objects)
            print(json.dumps(dict(new_session=s.session_id!=prior_session,same_cell=same_cell,
                                  stored_knowledge=prior_present,goal=p["goal"],projection="retrieved_verification" in p,
                                  explicit_lookup=bool(ref),historical=p.get("retrieved_experience",[]))))
            assert same_cell and prior_present and not ref and "retrieved_verification" not in p
            assert any(item["scope_relationship"]=="PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"
                       for item in p["retrieved_experience"])
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
    asyncio.run(run())
