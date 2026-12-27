"""Normal EAT -> independently correlated effect -> L2 -> preserved innate plus proof."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEntityFact, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.memory import memory
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import GameChild
from test_v02_c2_question import MODEL, QuestionBackend


class FoodWitness(GameChild):
    kind=None
    async def receive(self):
        row=await super().receive()
        if not isinstance(row,MineflayerObservation):
            return row
        s=row.snapshot
        near=(MineflayerEntityFact(33,self.kind,"mob",1,replace(s.position,x=s.position.x+1)),) if self.kind else ()
        return replace(row,snapshot=replace(s,nearby_entities=near,
            nearby_entities_coverage=replace(s.nearby_entities_coverage,candidate_count=len(near)),
            observed_objects=ObservedObjects("minecraft:overworld",1,(ObservedBlock(1,64,0,"chest"),),())))

class FoodBackend(QuestionBackend):
    def __init__(self,mode):
        super().__init__(result={"result":{"question":"食べ物を確認したい。","hypotheses":[]}})
        self.answer_mode=mode
        self.allow_question=False
    def _http(self,path,payload=None):
        if path=="/v1/chat/completions":
            view=json.loads(payload["messages"][1]["content"])
            if "grammar" in payload:
                self.selects.append(view)
                opts=view["options"]
                selected=next((key for skill in (("EAT","QUESTION") if self.allow_question else ("EAT",)) for key,o in opts.items()
                    if isinstance(o,dict) and o["skill"]["skill_id"]==skill),
                    next(key for key,o in opts.items() if o=="DEFER"))
                return {"model":MODEL,"choices":[{"finish_reason":"length","message":{"role":"assistant","content":selected}}],
                    "usage":{"prompt_tokens":3,"completion_tokens":1}}
            self.result={"result":{"question":"前に食べられた物は今後も食料になるか？","hypotheses":[]}}
            offer=view.get("classification_offer")
            if offer and self.answer_mode!="none":
                self.result["classification_delta"]={
                    "evidence_id":offer["evidence_id"],"subject":offer["subject"] if self.answer_mode!="invented" else "stone",
                    "category":offer["category"]}
        return super()._http(path,payload)

@pytest.mark.parametrize("mode,expected", [("corroborate","CORROBORATED"),("invented","INVALID"),
                                         ("none","NONE"),("eat-early","NONE")])
def test_correlated_eat_classification_preserves_innate(tmp_path,monkeypatch,mode,expected):
    root=tmp_path/"self"
    sid=create(root,"食べ物と安全を気にする。",[])
    with memory(root,sid) as db:
        original=db._db.execute("SELECT id,source,payload FROM records WHERE kind='CLASSIFICATION' AND target_type='bread'").fetchone()
    journal=EffectJournal.create(root/"world.sqlite3",sid)
    child=FoodWitness(journal,"eat-early" if mode=="eat-early" else "eat")
    body=LiveBody(child.started.config,journal=journal,operations=frozenset({"EAT"}))
    async def launch(*args,**kwargs):
        return child
    monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
    model=FoodBackend(mode)
    async def run():
        stop,worker,s=await started(root,model,body)
        try:
            await until(lambda:any(e["skill_id"]=="EAT" for e in events(s,"RUN_ENDED")))
            eat=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]=="EAT" and e["operation"]=="EAT")
            if mode=="eat-early":
                assert eat["outcome"]=="UNKNOWN" and "classification_evidence" not in eat
                return
            assert eat["reason"]=="OBSERVED_CONSUMPTION"
            assert eat["native_evidence"]["classification_quantities"]==[[10,1],[15,0]]
            event=next(e for e in s.individual.continuity.history if e["event_type"]=="RUN_ENDED"
                       and e["payload"].get("classification_evidence"))
            rid=event["session_id"]+":"+event["event_id"]
            await until(lambda:s.memory.inspect(rid) is not None)
            # Let the ordinary post-eat choice settle before inserting a
            # new real stimulus, rather than racing its frozen options.
            await asyncio.sleep(.05)
            before=sum(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED"))
            model.allow_question=True
            child.food=14
            child.kind="pig"
            child.emit("health")
            await s.perception.wait_through(child.seq)
            await until(lambda:sum(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED"))>before)
            question=[e for e in events(s,"RUN_ENDED") if e["skill_id"]=="QUESTION"][-1]
            assert question["reason"]=="QUESTION_REGISTERED" and question["classification_update"]==expected
            offer=json.loads(model.requests[-1]["messages"][1]["content"])["classification_offer"]
            assert offer["evidence_id"]==rid and offer["subject"]=="bread" and offer["category"]=="Food"
            assert offer["prior_id"]==original[0] and offer["prior_category"]=="Food"
            evidence=s.memory.inspect(rid+":classification-support:Food")
            if mode=="corroborate":
                assert evidence["payload"]["classification_status"]=="SUPPORTED"
                assert evidence["payload"]["source_ref"]==rid
                assert evidence["payload"]["epistemic_status"]=="INFERRED"
                assert s.memory.verification_knowledge(rid+":classification-support:Food",
                    s.execution._experience_scope(),s.perception.body_frame.observed_objects) is None
            else:
                assert evidence is None
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
    asyncio.run(run())
    with memory(root,sid) as db:
        assert db._db.execute("SELECT id,source,payload FROM records WHERE kind='CLASSIFICATION' AND target_type='bread'").fetchone()==original
        assert db.classify("stone")=="Unknown"
        assert db._db.execute("SELECT count(*) FROM records WHERE kind='KNOWLEDGE'").fetchone()[0]==int(mode=="corroborate")
