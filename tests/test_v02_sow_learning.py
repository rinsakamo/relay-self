"""Sowing is material evidence, not crop yield/food authority. Actual Runtime."""
import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEntityFact, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.agro import AGRO_OPERATIONS
from relay_v02.memory import memory
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c2_question import MODEL
from test_v02_c_agro import CropChild
from test_v02_learned_material import MaterialBackend


class SeedBody(CropChild):
    kind=None

    async def receive(self):
        row=await super().receive()
        if not isinstance(row,MineflayerObservation) or self.kind is None:
            return row
        s=row.snapshot
        mob=MineflayerEntityFact(35,self.kind,"mob",1,replace(s.position,x=s.position.x+1))
        return replace(row,snapshot=replace(s,nearby_entities=(mob,),
            nearby_entities_coverage=replace(s.nearby_entities_coverage,candidate_count=1)))


class SeedModel(MaterialBackend):
    ready_for_question=False
    def _http(self,path,payload=None):
        if path=="/v1/chat/completions" and "grammar" in payload:
            view=json.loads(payload["messages"][1]["content"])
            self.selects.append(view)
            options=view["options"]
            priority=("SOW","HARVEST","QUESTION") if self.ready_for_question else ("SOW","HARVEST")
            chosen=next((key for skill in priority for key,c in options.items()
                         if isinstance(c,dict) and c["skill"]["skill_id"]==skill),
                        next(key for key,c in options.items() if c=="DEFER"))
            return {"model":MODEL,"choices":[{"finish_reason":"length","message":{"role":"assistant","content":chosen}}],
                    "usage":{"prompt_tokens":3,"completion_tokens":1}}
        return super()._http(path,payload)


@pytest.mark.parametrize("operation,mode,expected",[
    ("SOW","learn","APPLIED"),("SOW","correct","CORRECTED"),
    ("SOW","conflict","HELD_CONFLICT"),("SOW","invalid","INVALID"),
    ("SOW","no-spend","NONE"),("HARVEST","learn","NONE"),
])
def test_sow_material_from_bound_seed_consumption_only(tmp_path,monkeypatch,operation,mode,expected):
    root=tmp_path/"self"
    owner=create(root,"作物を育てたい。",[])
    if mode in {"correct","conflict"}:
        with memory(root,owner) as db:
            db._db.execute("INSERT INTO records VALUES (?,'CLASSIFICATION','wheat_seeds','Correction',?)",
                           (str(uuid4()),json.dumps({"category":"Unknown","prior":"unclassified"})))
            db.commit()
    journal=EffectJournal.create(root/"world.sqlite3",owner)
    child=SeedBody(journal,operation,"no-spend" if mode=="no-spend" else "ok")
    body=LiveBody(child.started.config,journal=journal,operations=AGRO_OPERATIONS)
    backend=SeedModel(mode)
    async def launch(*args,**kwargs):
        return child
    monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
    async def run():
        stop,worker,s=await started(root,backend,body)
        try:
            await until(lambda:any(e["skill_id"]==operation for e in events(s,"RUN_ENDED")))
            row=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]==operation)
            assert s.memory.classify("wheat_seeds")=="Unknown"
            if mode=="no-spend":
                assert row["outcome"]=="UNKNOWN" and "classification_evidence" not in row
                return
            assert row["outcome"]=="SUCCESS"
            event=next(e for e in s.individual.continuity.history if e["event_type"]=="RUN_ENDED"
                       and e["payload"]["skill_id"]==operation)
            rid=event["session_id"]+":"+event["event_id"]
            await until(lambda:s.memory.inspect(rid) is not None)
            scope=s.execution._experience_scope()
            assert scope is not None and scope.level=="minecraft:overworld"
            if operation=="SOW":
                assert row["native_evidence"]["sow_classification"]["before"]==[3,0]
                assert row["native_evidence"]["sow_classification"]["after"]==[2,0]
                assert row["classification_evidence"]["subject"]=="wheat_seeds"
                assert scope==s.execution._experience_scope()
                assert s.memory.material_evidence(rid,scope).crop=="wheat"
            else:
                assert "classification_evidence" not in row and s.memory.material_evidence(rid,scope) is None
            await asyncio.sleep(.05)
            backend.ready_for_question=True
            child.kind="pig"
            child.emit("entities")
            await s.perception.wait_through(child.seq)
            await until(lambda:any(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED")))
            question=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]=="QUESTION")
            prompt=json.loads(backend.requests[-1]["messages"][1]["content"])
            assert question["reason"]=="QUESTION_REGISTERED" and question["classification_update"]==expected
            if operation=="SOW":
                offer=prompt["classification_offer"]
                assert offer["subject"]=="wheat_seeds" and offer["crop"]=="wheat"
                assert offer["condition"]=="observed_sowing_seed_consumed"
                assert offer["target"]==row["target"] and "product" not in offer
            else:
                assert "classification_offer" not in prompt
            assert s.memory.classify("wheat")=="Unknown" and s.memory.classify("pig")=="Unknown"
            assert s.memory.classify("wheat_seeds")==("Material" if expected in {"APPLIED","CORRECTED"} else "Unknown")
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
    asyncio.run(run())
    with memory(root,owner) as db:
        assert db.classify("wheat_seeds")==("Material" if expected in {"APPLIED","CORRECTED"} else "Unknown")
        assert db.classify("wheat")=="Unknown"
        if expected in {"APPLIED","CORRECTED"}:
            row=db._db.execute("SELECT payload FROM records WHERE kind='CLASSIFICATION' AND target_type='wheat_seeds'").fetchone()
            saved=json.loads(row[0])
            assert saved["conditions"]["operation"]=="SOW" and saved["conditions"]["crop"]=="wheat"
            assert db.inspect(saved["source_ref"])["kind"]=="EXPERIENCE"
            if expected=="CORRECTED":
                assert saved["previous_classification"]["payload"]=={"category":"Unknown","prior":"unclassified"}
