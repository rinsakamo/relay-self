"""Exact observed block-name prediction across a correlated independent inspection."""
import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.memory import memory
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import CONFIGURED, script
from test_v02_question_inspection import InspectBackend
from test_v02_typed_block_verification import VerificationBody


class ChangedBlock(VerificationBody):
    def __init__(self,journal,mode):
        self.change_mode=mode
        self.changed=False
        super().__init__(journal,missing=mode=="missing")

    async def send_clear_controls(self,key,*,witness):
        await super().send_clear_controls(key,witness=witness)
        self.changed=self.change_mode=="changed"

    async def receive(self):
        row=await super().receive()
        if (not self.changed or not isinstance(row,MineflayerObservation)
                or row.snapshot.observed_objects is None):
            return row
        objects=row.snapshot.observed_objects
        blocks=tuple(replace(b,block="spruce_log") if b.block=="oak_log" else b for b in objects.blocks)
        return replace(row,snapshot=replace(row.snapshot,observed_objects=replace(objects,blocks=blocks)))


@pytest.mark.parametrize("mode,expected",[("same","SUPPORTED"),("changed","REFUTED"),("missing","UNDETERMINED")])
def test_exact_registry_predicate_actual_runtime(tmp_path,monkeypatch,mode,expected):
    root=tmp_path/"self"
    owner=create(root,"同じものが残っているか調べる。",[])
    journal=EffectJournal.create(root/"world.sqlite3",owner)
    child=ChangedBlock(journal,mode)
    body=LiveBody(CONFIGURED,journal=journal,operations=frozenset({"MOVE"}))
    script(monkeypatch,child)
    backend=InspectBackend("move")
    backend.result["result"]["hypotheses"][0]["check"]["expected_block"]="oak_log"
    async def run():
        stop,worker,s=await started(root,backend,body)
        try:
            await until(lambda:any(e["skill_id"]=="MOVE" for e in events(s,"RUN_ENDED")))
            result=next(e for e in events(s,"RUN_ENDED") if e["skill_id"]=="MOVE")
            assert result["reason"]=="OBSERVED_ARRIVAL"
            check=result["hypothesis_verification"]
            assert check["status"]==expected
            old=s.memory.inspect(check["question_id"])["payload"]
            hyp=old["result"]["hypotheses"][0]
            assert old["epistemic_status"]=="HYPOTHETICAL" and hyp["status"]==expected
            assert hyp["evidence"]["predicate"]=="BLOCK_NAME" and hyp["evidence"]["expected_block"]=="oak_log"
            assert hyp["evidence"]["observed_block"]==({"same":"oak_log","changed":"spruce_log","missing":None}[mode])
            return check["question_id"],check["knowledge_id"]
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
    qid,kid=asyncio.run(run())
    with memory(root,owner) as db:
        assert db.inspect(qid)["payload"]["result"]["hypotheses"][0]["status"]==expected
        if kid:
            assert db.inspect(kid)["kind"]=="KNOWLEDGE"
        else:
            assert mode=="missing"
