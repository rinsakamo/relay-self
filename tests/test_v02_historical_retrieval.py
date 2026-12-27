"""Restart L2 recall and stopped-copy indexed census, CPU only."""
import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from uuid import uuid4

from relay_v02.decision import Skill
from relay_v02.execution import Result
from relay_v02.memory import ExperienceScope, attributed_scope, memory
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c2_question import QuestionBackend
from test_v02_cognitive_motives_runtime import PositiveWorld
from test_v02_l2_retrieval import PRIVATE, row


def test_indexed_historical_same_self_past_sessions_only(tmp_path):
    root = tmp_path / "self"
    owner = create(root, "Self", [])
    current = ExperienceScope(owner, str(uuid4()), 1, "minecraft:overworld", 1)
    previous = replace(current, session_id=str(uuid4()))
    past_items = [row(previous, date=f"2026-01-0{i}T00:00:00+00:00") for i in (1,2,3)]
    with memory(root, owner) as db:
        for event in past_items:
            db._store(event, previous)
        for scope in (replace(current, body_epoch=2), replace(previous, level="minecraft:nether"),
                      replace(previous, self_id="different")):
            db._store(row(scope), scope)
        db._store(row(previous))  # No scope provenance: never backfill.
        db.commit()
    # Migration creates the derived expression index once without changing prior rows.
    with closing(sqlite3.connect(root / "memory.sqlite3")) as old:
        records = old.execute("SELECT * FROM records ORDER BY id").fetchall()
        old.execute("DROP INDEX experience_owner_level_topic_recent")
    with memory(root, owner) as db:
        assert db._db.execute("SELECT * FROM records ORDER BY id").fetchall() == records
        result = db.retrieve_historical(current, "view")
        assert [e.event_id for e in result] == [past_items[2]["event_id"], past_items[1]["event_id"]]
        assert all(e.view()["scope_relationship"]=="PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN" for e in result)
        assert PRIVATE not in json.dumps([e.view() for e in result])
        assert [e.event_id for e in db.retrieve_historical(current, "view", exclude_event_ids=(result[0].ref,))] == [
            past_items[1]["event_id"],past_items[0]["event_id"]]
        assert not db.retrieve_historical(replace(current,self_id="different"),"view")
        assert not db.retrieve_historical(current,"food")
        assert not db.retrieve(current,"view")
        params=(owner,current.level,"view",current.session_id,2)
        plan=[r[-1] for r in db._db.execute("EXPLAIN QUERY PLAN "+db._historical_query(()),params)]
        assert any("SEARCH" in p and "experience_owner_level_topic_recent" in p for p in plan)
        assert not any("SCAN" in p or "TEMP B-TREE" in p for p in plan)


def test_restarted_runtime_projects_saved_history_only_in_l2(tmp_path):
    async def case():
        root = tmp_path / "self"
        owner = create(root, "Self", [])
        model, body = QuestionBackend(), PositiveWorld()
        stop, worker, first = await started(root, model, body)
        try:
            await first.perception.wait_through(body.publish("oak_log",0))
            ex=first.execution
            scope=attributed_scope(first.perception,ex.capability.motive_scope())
            assert scope is not None
            ref=ex._ref()
            detail=ex._detail(ref, Skill("LOOK","LOOK","Gaze",PRIVATE), "inspect","A")
            ex._end(ref,detail,Result(ref,"SUCCESS","OBSERVED_FOCUS"))
            await until(lambda:len(first.memory.retrieve(scope,"view"))==1)
            prior=first.memory.retrieve(scope,"view")[0]
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
        new_model,new_body=QuestionBackend(),PositiveWorld()
        stop,worker,current=await started(root,new_model,new_body)
        try:
            assert current.perception.self_id==owner and current.perception.session_id!=scope.session_id
            for sample,pose in [("oak_log",0),("oak_log",1),(None,1),("chest",1)]:
                await current.perception.wait_through(new_body.publish(sample,pose))
            await until(lambda:any(e["skill_id"]=="QUESTION" for e in events(current,"RUN_ENDED")))
            assert len(new_model.requests)==1
            assert "retrieved_experience" not in json.dumps(new_model.selects)
            prompt=json.loads(new_model.requests[0]["messages"][1]["content"])
            assert [e["scope_relationship"] for e in prompt["retrieved_experience"]]==[
                "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"]
            assert PRIVATE not in json.dumps(prompt)
            end=next(r for r in events(current,"RUN_ENDED") if r["skill_id"]=="QUESTION")
            stored=current.memory.inspect(end["question_id"])["payload"]
            assert stored["source"]["experience_refs"]==[list(prior.ref)]
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(case())


def test_stopped_copy_reports_real_index_queries_without_raw_history(tmp_path):
    import importlib.util
    from pathlib import Path
    root=tmp_path/"self"
    owner=create(root,"Self",[])
    first=ExperienceScope(owner,str(uuid4()),1,"minecraft:overworld",1)
    latest=replace(first,session_id=str(uuid4()))
    with memory(root,owner) as db:
        db._store(row(first),first)
        db._store(row(latest),latest)
        db.commit()
    spec=importlib.util.spec_from_file_location("census",Path(__file__).parents[1]/"tools/v02_stage_c.py")
    census=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(census)
    file=root/"memory.sqlite3"
    previous=file.read_bytes()
    report=census.report(root)
    assert file.read_bytes()==previous
    assert report["missing_retrieval_indexes"]==[]
    lookup=report["one_offline_latest_skill_lookup"]
    assert lookup["exact"]["indexed"] and lookup["historical"]["indexed"]
    assert lookup["exact"]["returned"]==lookup["historical"]["returned"]==1
    assert lookup["status"]=="MEASURED_OFFLINE_QUERY"
    assert PRIVATE not in json.dumps(report) and report["mvp"]=="NOT_EVALUATED"
