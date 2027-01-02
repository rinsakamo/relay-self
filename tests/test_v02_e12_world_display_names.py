"""Actual Node registry projection → strict native Body → Perception → Memory → AITuber."""
import asyncio
import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerLaunchConfig,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_observe import MineflayerObservationBody
from relay_v02.decision import Context
from relay_v02.disclosure import SharedContext
from relay_v02.display_names import DisplayName
from relay_v02.memory import ExperienceScope, memory
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import Ref
from relay_v02.state import Soul
from test_v02_dream_experience_memory import event
from test_v02_e12_related_search import binding

ADAPTER = Path(__file__).resolve().parents[1]/"adapters"/"mineflayer"


def uid():
    return str(uuid4())


def native_rows(extra=True, empty=False):
    env = dict(os.environ)
    if not extra:
        env.pop("RELAY_MINECRAFT_CLIENT_ROOT", None)
    if not shutil.which("node") or not (ADAPTER/"node_modules"/"minecraft-data").exists():
        pytest.skip("locked Mineflayer Node dependency is not installed")
    return json.loads(subprocess.check_output(["node",str(ADAPTER/"display_name_fixture.mjs"),
                                              "empty" if empty else "inventory"],env=env,text=True))


async def write_frame(db, sid, origin, raw, *, domain="minecraft:1.21.8"):
    body=MineflayerObservationBody(MineflayerLaunchConfig(port=25579,username="RelayTrial",version="1.21.8"))
    body._identity=(sid,origin)
    async def receive():
        return parse_mineflayer_line(json.dumps(raw))
    body._read_native=receive
    frame=await body._next(spawn=True)
    p=Perception(sid,origin)
    db.knowledge_domain=domain
    p.subscribe_frames(db.accept_display_names)
    assert p.receive(frame)
    assert not p.receive(frame)
    assert p.receive(replace(frame,sequence=frame.sequence+1))
    return frame


def compile_context(db, sid, current, refs, query):
    soul=Soul("わたしはリルム。")
    state=NS(self_id=sid,soul=soul,understanding=NS(revision=0),continuity=NS(history=[]))
    context=Context(state,NS(memory=db,perception=NS(session_id=current,get=lambda key:NS(state=NS(value=1)))),
                    disclosure=SharedContext(sid,soul.version,refs,experience_context=True))
    b=binding(current,query)
    snap=context.retrieve_related_talk(b)
    return context.compile_reply(b,Ref(sid,current,uid(),uid()),4096,talk_recall=snap,talk_remaining=2)


@pytest.mark.parametrize("localization", [False, True])
def test_exact_real_registry_source_names_retrieve_only_granted_session(localization,tmp_path):
    if localization and not os.getenv("RELAY_MINECRAFT_CLIENT_ROOT"):
        pytest.skip("optional actual official client locale resource not configured")
    sid,origin,foreign,current=uid(),uid(),uid(),uid()
    raw=native_rows(extra=localization)
    labels=raw["snapshot"]["display_names"]
    # Query content is the actual client-visible name, not a hand-coded alias.
    names={r["subject"]:r["text"] for r in labels if r["language"]==("ja_jp" if localization else "en_us")}
    assert set(names)=={"bread","apple","oak_log","oak_planks"}
    async def work(db):
        writer=asyncio.create_task(db.consume())
        try:
            frame=await write_frame(db,sid,origin,raw)
            assert len(frame.display_names)==len(labels)
            assert db._accepted==1  # duplicate frames/name sets are not experiences
            sc=ExperienceScope(sid,origin,1,"minecraft:overworld",1)
            fsc=replace(sc,session_id=foreign,level="foreign:overworld")
            rows=[]
            for target,scope in (("bread",sc),("apple",sc),("bread",fsc),("bread",sc)):
                ev=event(scope,skill="EAT",reason="OBSERVED_CONSUMPTION",target=target,
                         evidence={"before":1,"ack":2,"after":3,"classification_quantities":[[12,1],[17,0]]})
                rows.append((scope.session_id,ev["event_id"]))
                with db.attributing(scope):
                    db.accept(ev)
            await db.wait_checkpoint_prefix(db.checkpoint_prefix())
            return rows
        finally:
            await db.queue.put(None)
            await writer
    with memory(tmp_path,sid,seed={}) as db:
        refs=asyncio.run(work(db))
        assert db._db.execute("SELECT count(*) FROM records WHERE kind='KNOWLEDGE' AND source='WorldBodyDisplay'").fetchone()[0]==len(labels)
        assert db._db.execute("SELECT count(*) FROM records WHERE kind='EXPERIENCE'").fetchone()[0]==4
        db.commit()
    # Subsequent World/Body uses same persistent Self. No oracle/import/grants
    # for label records; the exact experienced subjects alone are authorized.
    with memory(tmp_path,sid) as db:
        for subject in ("bread","apple"):
            query=(names[subject]+"を覚えてる？" if localization else names[subject])
            match=compile_context(db,sid,current,tuple(refs[:2]),query)
            assert match.recall_status=="MATCHED"
            assert len(match.shared_observations)==1
            row=json.loads(match.prompt)["shared_experience"][0]
            assert row["subject"]=={"item":subject}
            assert row["display_names"]["source"]=="WorldBodyDisplay"
            assert row["display_names"]["subjects"][subject]["ja_jp" if localization else "en_us"]==names[subject]
            assert "must-not-project" not in match.prompt
        if localization:
            assert names["bread"]=="パン"  # assertion on actual official asset, not fixture labels
            assert compile_context(db,sid,current,(refs[2],),names["bread"]).recall_status=="NO_MATCH"
        denied=compile_context(db,sid,current,(),names["bread"])
        assert not denied.shared_observations and not denied.recall_facts and denied.recall_status is None
        if not localization:
            assert compile_context(db,sid,current,(refs[0],),"パン").recall_status=="NO_MATCH"


def test_reject_unseen_names_and_unready_snapshot_and_duplicate_row():
    raw=native_rows(extra=False)
    source=raw["snapshot"]["display_names"]
    for changes in ([dict(source[0],subject="unobserved")],source+[source[0]]):
        invalid=json.loads(json.dumps(raw))
        invalid["snapshot"]["display_names"]=changes
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(invalid))
    raw["snapshot"]["readiness"]["hand"]=False
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(raw))
    assert not native_rows(extra=False,empty=True)["snapshot"]["display_names"]


def test_mismatched_domain_cannot_seed_names(tmp_path):
    sid,origin=uid(),uid()
    with memory(tmp_path,sid,seed={}) as db:
        asyncio.run(write_frame(db,sid,origin,native_rows(extra=False),domain="other:1"))
        assert db._accepted==0


def test_conflicting_name_not_selected_and_no_foreign_type_or_session(tmp_path):
    sid,origin,current=uid(),uid(),uid()
    sc=ExperienceScope(sid,origin,1,"fixture:level",1)
    base=DisplayName("fixture:1","item","bread","ja_jp","SYNTHETIC_ONE","CLIENT_LANGUAGE","1"*40)
    change=replace(base,text="SYNTHETIC_TWO",digest="2"*40)
    wrong=replace(base,kind="block",text="BLOCK_ONLY")
    async def work(db):
        db.knowledge_domain="fixture:1"
        p=Perception(sid,origin)
        p.subscribe_frames(db.accept_display_names)
        writer=asyncio.create_task(db.consume())
        try:
            for seq,row in enumerate((base,change,wrong),1):
                assert p.receive(Frame(sid,origin,seq,seq,(State("BodyHealth",20),),display_names=(row,)))
            ev=event(sc,skill="EAT",reason="OBSERVED_CONSUMPTION",target="bread")
            with db.attributing(sc):
                db.accept(ev)
            await db.wait_checkpoint_prefix(db.checkpoint_prefix())
            return (origin,ev["event_id"])
        finally:
            await db.queue.put(None)
            await writer
    with memory(tmp_path,sid,seed={}) as db:
        ref=asyncio.run(work(db))
        for term in ("SYNTHETIC_ONE","SYNTHETIC_TWO","BLOCK_ONLY"):
            assert compile_context(db,sid,current,(ref,),term).recall_status=="NO_MATCH"
        # Canonical subject identity is still available; disagreement does not
        # delete or rewrite the actual historical experience.
        matched=compile_context(db,sid,current,(ref,),"bread")
        assert matched.recall_status=="MATCHED"
        assert "display_names" not in matched.shared_observations[0].view()


def test_complete_public_name_beats_nested_or_ambiguous_fragments():
    from relay_v02.talk_recall import RecallCandidate, related_candidates, talk_search_terms
    rows=tuple(RecallCandidate("EXPERIENCE",{"subject":{"item":key}},subjects=(key,),identity=(key,),
                               local_subject_labels=((key,(name,)),))
               for key,name in (("short","リンゴ"),("long","金のリンゴ"),("other","金のニンジン")))
    for query, expected in (("リンゴを覚えてる？",{"short"}),("金のリンゴを覚えてる？",{"long"}),
                            ("リンゴと金のニンジン",{"short","other"}),("リンゴジュース",set())):
        t,_=talk_search_terms(binding(uid(),query),[])
        assert {r.identity[0] for r in related_candidates(rows,t,source_text=query)}==expected
