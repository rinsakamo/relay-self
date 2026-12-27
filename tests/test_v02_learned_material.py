"""Actual Runtime with a typed CRAFT receipt and ordinary QUESTION classification proposal."""
import asyncio
import json
from dataclasses import replace
from uuid import uuid4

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
from test_v02_c2_question import MODEL, QuestionBackend
from test_v02_c_creation import CreateChild


class Witness(CreateChild):
    kind=None
    async def receive(self):
        row=await super().receive()
        if not isinstance(row,MineflayerObservation):
            return row
        sample=row.snapshot
        near=(MineflayerEntityFact(42,self.kind,"mob",1,replace(sample.position,x=sample.position.x+1)),) if self.kind else ()
        return replace(row,snapshot=replace(sample,nearby_entities=near,
             nearby_entities_coverage=replace(sample.nearby_entities_coverage,candidate_count=len(near)),
             observed_objects=ObservedObjects("minecraft:overworld",1,(ObservedBlock(3,64,0,"chest"),),())))

class MaterialBackend(QuestionBackend):
    def __init__(self,mode):
        super().__init__(result={"result":{"question":"材質を理解したい。","hypotheses":[]}})
        self.proposal_mode=mode
    def _http(self,path,payload=None):
        if path=="/v1/chat/completions":
            view=json.loads(payload["messages"][1]["content"])
            if "grammar" in payload:
                self.selects.append(view)
                options=view["options"]
                selected=next((key for skill in ("CRAFT","QUESTION") for key,option in options.items()
                   if isinstance(option,dict) and option["skill"]["skill_id"]==skill),
                   next(key for key,v in options.items() if v=="DEFER"))
                return {"model":MODEL,"choices":[{"finish_reason":"length","message":{"role":"assistant","content":selected}}],
                        "usage":{"prompt_tokens":3,"completion_tokens":1}}
            self.result={"result":{"question":"素材として使える条件は何だろう？","hypotheses":[]}}
            offer=view.get("classification_offer")
            if offer and self.proposal_mode!="none":
                self.result["classification_delta"]={
                    "evidence_id":offer["evidence_id"],"subject":offer["subject"],
                    "category":"Food" if self.proposal_mode=="invalid" else "Material",
                }
                if self.proposal_mode in {"correct","wrong-prior","stale-prior"}:
                    self.result["classification_delta"].update(
                        op="CORRECT_UNKNOWN", prior_id=offer["prior_id"] if self.proposal_mode!="wrong-prior" else "foreign")
        return super()._http(path,payload)

@pytest.mark.parametrize("mode,expected", [("learn","APPLIED"),("conflict","HELD_CONFLICT"),
    ("invalid","INVALID"),("none","NONE"),("ack-only","NONE"),
    ("correct","CORRECTED"),("wrong-prior","INVALID"),("stale-prior","REJECTED")])
def test_classification_from_actual_craft_and_proposed_question(tmp_path,monkeypatch,mode,expected):
    root=tmp_path/"self"
    sid=create(root,"素材を調べたい。",[])
    if mode in {"conflict","correct","wrong-prior","stale-prior"}:
        with memory(root,sid) as db:
            db._db.execute("INSERT INTO records VALUES (?,'CLASSIFICATION','oak_log','Correction',?)",
                       (str(uuid4()),json.dumps({"category":"Unknown","correction":"prior"})))
            db.commit()
    journal=EffectJournal.create(root/"world.sqlite3",sid)
    child=Witness(journal,"ack-only" if mode=="ack-only" else None)
    body=LiveBody(child.started.config,journal=journal,operations=frozenset({"CRAFT","PLACE"}))
    backend=MaterialBackend(mode)
    async def launch(*args, **kwargs):
        return child
    monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
    async def run():
        stop,worker,s=await started(root,backend,body)
        try:
            await until(lambda:any(e["skill_id"]=="CRAFT" for e in events(s,"RUN_ENDED")))
            craft=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]=="CRAFT")
            assert s.memory.classify("oak_log")=="Unknown"
            if mode=="ack-only":
                assert craft["outcome"]=="UNKNOWN" and "material_evidence" not in craft
                return
            assert craft["native_evidence"]["craft_quantities"]==[[1,0],[0,4]]
            assert "material_evidence" in craft
            event=next(e for e in s.individual.continuity.history if e["event_type"]=="RUN_ENDED"
                       and e["payload"]["skill_id"]=="CRAFT")
            record_id=event["session_id"]+":"+event["event_id"]
            await until(lambda:s.memory.inspect(record_id) is not None)
            count=sum(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED"))
            if mode=="stale-prior":
                backend.mode="hold"
            child.kind="pig"
            child.emit("entities")
            await s.perception.wait_through(child.seq)
            if mode=="stale-prior":
                await until(backend.dispatched.is_set)
                # Simulate a distinct correction arriving after the exact
                # proposal was bound, not a new source/authority.
                with s.memory._lock:
                    s.memory._db.execute("UPDATE records SET payload=? WHERE kind='CLASSIFICATION' AND target_type='oak_log'",
                        (json.dumps({"category":"Unknown","correction":"newer"}),))
                backend.release.set()
            await until(lambda:sum(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED"))>count)
            end=[e for e in events(s,"RUN_ENDED") if e["skill_id"]=="QUESTION"][-1]
            prompt=json.loads(backend.requests[-1]["messages"][1]["content"])
            assert prompt["classification_offer"]["evidence_id"]==record_id
            assert end["reason"]=="QUESTION_REGISTERED"
            assert end["classification_update"]==expected
            assert s.memory.classify("oak_log")==("Material" if mode in {"learn","correct"} else "Unknown")
            assert s.memory.classify("oak_planks")=="Unknown"
            assert s.memory.classify("pig")=="Unknown"
            if mode in {"learn","correct"}:
                scope=s.execution._experience_scope()
                offer=s.memory.material_evidence(record_id,scope)
                assert s.memory.accept_material_classification(offer,offer,scope)=="UNCHANGED"
                assert s.memory.accept_material_classification(offer,offer,replace(scope,body_epoch=9))=="REJECTED"
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
    asyncio.run(run())
    with memory(root,sid) as db:
        assert db.classify("oak_log")==("Material" if mode in {"learn","correct"} else "Unknown")
        if mode in {"learn","correct"}:
            row=db._db.execute("SELECT payload FROM records WHERE kind='CLASSIFICATION' AND target_type='oak_log'").fetchone()
            payload=json.loads(row[0])
            assert payload["conditions"]=={"operation":"CRAFT","product":"oak_planks"}
            assert payload["epistemic_status"]=="INFERRED"
            assert db.inspect(payload["source_ref"])["kind"]=="EXPERIENCE"
        if mode in {"conflict","wrong-prior","correct","stale-prior"}:
            row=db._db.execute("SELECT id,source,payload FROM records WHERE kind='CLASSIFICATION' AND target_type='oak_log'").fetchone()
            payload=json.loads(row[2])
            if mode=="correct":
                assert row[1]=="Execution"
                assert payload["previous_classification"]==dict(
                    id=row[0],source="Correction",payload={"category":"Unknown","correction":"prior"})
            else:
                assert row[1]=="Correction" and payload["correction"]==("newer" if mode=="stale-prior" else "prior")


def test_observed_placement_input_learns_material_not_recipe(tmp_path,monkeypatch):
    root=tmp_path/"self"
    sid=create(root,"板材を使ってみたい。",[])
    journal=EffectJournal.create(root/"world.sqlite3",sid)
    child=Witness(journal)
    body=LiveBody(child.started.config,journal=journal,operations=frozenset({"CRAFT","PLACE"}))
    async def launch(*args,**kwargs):
        return child
    monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
    class PlaceModel(MaterialBackend):
        allow_question=False
        def _http(self,path,payload=None):
            if path=="/v1/chat/completions" and "grammar" in payload:
                view=json.loads(payload["messages"][1]["content"])
                self.selects.append(view)
                options=view["options"]
                selected=next((key for skill in (("CRAFT","PLACE","QUESTION") if self.allow_question else ("CRAFT","PLACE"))
                               for key,option in options.items() if isinstance(option,dict)
                               and option["skill"]["skill_id"]==skill),
                              next(key for key,value in options.items() if value=="DEFER"))
                return {"model":MODEL,"choices":[{"finish_reason":"length","message":{"role":"assistant","content":selected}}],
                        "usage":{"prompt_tokens":3,"completion_tokens":1}}
            return super()._http(path,payload)

    model=PlaceModel("learn")
    async def run():
        stop,worker,s=await started(root,model,body)
        try:
            await until(lambda:any(e["skill_id"]=="PLACE" for e in events(s,"RUN_ENDED")))
            place=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]=="PLACE")
            assert place["reason"]=="OBSERVED_PLACEMENT"
            assert place["native_evidence"]["classification_quantities"]==[[4,0],[3,1]]
            assert place["classification_evidence"]["subject"]=="oak_planks"
            event=next(e for e in s.individual.continuity.history if e["event_type"]=="RUN_ENDED"
                       and e["payload"]["skill_id"]=="PLACE")
            ref=event["session_id"]+":"+event["event_id"]
            await until(lambda:s.memory.inspect(ref) is not None)
            model.allow_question=True
            child.kind="pig"
            child.emit("entities")
            await s.perception.wait_through(child.seq)
            await until(lambda:any(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED")))
            end=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]=="QUESTION")
            assert end["classification_update"]=="APPLIED"
            prompt=json.loads(model.requests[-1]["messages"][1]["content"])
            assert prompt["classification_offer"]["condition"]=="observed_placement_input"
            assert prompt["classification_offer"]["subject"]=="oak_planks"
            assert s.memory.classify("oak_planks")=="Material" and s.memory.classify("oak_log")=="Unknown"
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
    asyncio.run(run())
    with memory(root,sid) as db:
        assert db.classify("oak_planks")=="Material"
