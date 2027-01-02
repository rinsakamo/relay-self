"""Bounded real Memory prioritizes an independent possible counterexample."""
from dataclasses import replace

from relay_v02.memory import memory
from test_v02_dream_experience_memory import SCOPE, event


def test_related_pair_before_unrelated_newer_positive(tmp_path):
    failure=event(outcome="FAILED",reason="DESTINATION_BLOCKED",at="2026-01-01T00:00:00+00:00")
    unrelated=event(at="2026-01-04T00:00:00+00:00",target="frontier:55:left:16")
    foreign_scope=replace(SCOPE,native_epoch=5)
    foreign=event(foreign_scope,at="2026-01-05T00:00:00+00:00")
    success=event(at="2026-01-02T00:00:00+00:00")
    with memory(tmp_path,"self",seed={}) as db:
        for item,scope in ((failure,SCOPE),(unrelated,SCOPE),(foreign,foreign_scope),(success,SCOPE)):
            db._store(item,scope)
        result=db.dream_candidates("current",0)
        assert [r.record_id for r in result]==[
            f"{SCOPE.session_id}:{x['event_id']}" for x in (failure,success)]
        assert db.review_dream_experiences(result,"current",0)
        assert {r.record_id for r in db.dream_candidates("current",0)}=={
            f"{SCOPE.session_id}:{x['event_id']}" for x in (unrelated,foreign)}


def test_sleep_review_commits_conditional_pair_and_restores(tmp_path, monkeypatch):
    import asyncio
    import json
    from uuid import uuid4

    from relay_v02.storage import create, restore
    from test_v02_dream_experience_runtime import run_sleep

    async def scenario():
        root=tmp_path/"self"
        self_id=create(root,"経験から学びたい。",[])
        scope=replace(SCOPE,self_id=self_id,session_id=str(uuid4()))
        failure=event(scope,outcome="FAILED",reason="DESTINATION_BLOCKED")
        success=event(scope)
        ids=[f"{scope.session_id}:{item['event_id']}" for item in (failure,success)]
        with memory(root,self_id) as db:
            db._store(failure,scope)
            db._store(success,scope)
            before=[db.inspect(ident) for ident in ids]
            db.commit()
        note="前進は成功したことも止まったこともある。以前の条件が現在も成り立つかは未確認。"
        result=await run_sleep(root,monkeypatch,tmp_path/"review-wire.json","normal",
            {"result":{"evaluated_ids":[],"evaluated_experience_refs":["exp:1","exp:2"],
                       "changes":[{"op":"ADD","text":note,"epistemic_status":"INFERRED","lenses":["WORLD"]}]}})
        prompt=json.loads(result["requests"][0]["messages"][1]["content"])
        assert prompt["evidence_comparison"]["applicability"]=="CONDITIONS_NOT_PROVEN_EQUIVALENT"
        assert {v["record_id"] for v in prompt["experiences"].values()}==set(ids)
        assert result["ends"][0]["reason"]=="DREAM_REVIEWED"
        entry,=restore(root).understanding.entries
        assert entry["text"]==note and entry["epistemic_status"]=="INFERRED"
        assert entry["refs"][0]["experience_ids"]==ids
        with memory(root,self_id) as db:
            assert [db.inspect(ident) for ident in ids]==before
    asyncio.run(scenario())
