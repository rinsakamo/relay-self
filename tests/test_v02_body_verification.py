"""Matched inspection proof can verify one independent accepted Self body meter."""
import asyncio

import pytest

from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.memory import ExperienceScope, memory
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import CONFIGURED, script
from test_v02_question_inspection import InspectBackend
from test_v02_typed_block_verification import VerificationBody


@pytest.mark.parametrize("meter,expected,status",[("BodyHealth",20,"SUPPORTED"),("BodyHunger",19,"REFUTED"),
    ("Inventory",0,"SUPPORTED"),("Inventory",1,"REFUTED")])
def test_typed_body_prediction_in_real_inspection_run(tmp_path,monkeypatch,meter,expected,status):
    root=tmp_path/"self"
    sid=create(root,"安全に確認したい。",[])
    journal=EffectJournal.create(root/"world.sqlite3",sid)
    child=VerificationBody(journal)
    body=LiveBody(CONFIGURED,journal=journal,operations=frozenset({"MOVE"}))
    script(monkeypatch,child)
    backend=InspectBackend("move")
    backend.result["result"]["hypotheses"][0]["check"].update(meter=meter,expected_value=expected)
    if meter=="Inventory":
        backend.result["result"]["hypotheses"][0]["check"]["subject"]="apple"
    async def run():
        stop,worker,s=await started(root,backend,body)
        try:
            await until(lambda:any(e["skill_id"]=="MOVE" for e in events(s,"RUN_ENDED")))
            move=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]=="MOVE")
            check=move["hypothesis_verification"]
            assert check["status"]==status and journal.ready()
            question=s.memory.inspect(check["question_id"])["payload"]
            assert question["epistemic_status"]=="HYPOTHETICAL"
            hypothesis=question["result"]["hypotheses"][0]
            assert hypothesis["status"]==status
            proof=hypothesis["evidence"]
            if meter=="Inventory":
                assert proof["predicate"]=="INVENTORY_COUNT" and proof["observed_value"]==0
                assert proof["subject"]=="apple"
            else:
                assert proof["predicate"]=="BODY_METER" and proof["observed_value"]==20
            assert proof["expected_value"]==expected and proof["meter"]==meter
            assert "observed_block" not in proof
            assert s.memory.inspect(check["knowledge_id"])["payload"]["epistemic_status"]=="OBSERVED"
            context=s.execution._experience_scope()
            candidates=s.memory.verification_candidates(context,s.perception.body_frame.observed_objects)
            assert candidates[0]["cell_relationship"]=="INSPECTION_CONTEXT_ONLY"
            assert candidates[0]["epistemic_status"]=="REMEMBERED"
            return check["knowledge_id"]
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
    kid=asyncio.run(run())
    with memory(root,sid) as db:
        fact=db.inspect(kid)
        assert fact["kind"]=="KNOWLEDGE"
        old=db.inspect(fact["payload"]["question_id"])["payload"]
        scope=ExperienceScope(sid,"new-session",1,"minecraft:overworld",2)
        historical=db.related_verified_inspections(scope,old["observation"])
        assert historical[0]["record_id"]==kid
        assert historical[0]["cell_relationship"]=="INSPECTION_CONTEXT_ONLY"
        assert historical[0]["verification_status"]==status
        dream=db.dream_candidates("new-session",restore(root).generation)
        assert any(dict(row.verification).get("knowledge_id")==kid for row in dream)
