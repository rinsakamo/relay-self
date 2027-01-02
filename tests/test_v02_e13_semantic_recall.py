"""E13 candidate ranking never grants knowledge or unobserved identity."""
import asyncio
import json
import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from relay_v02.disclosure import SharedContext
from relay_v02.llama_talk_prompt import shared_talk_soul
from relay_v02.llama_think import reply_payload
from relay_v02.memory import ExperienceScope, memory
from relay_v02.runtime import start
from relay_v02.semantic_recall import (
    BekkoCPU,
    association_weights,
    candidate_text,
    select_semantic,
    type_supported_score,
)
from relay_v02.state import now
from relay_v02.storage import create, restore
from relay_v02.talk_recall import RecallCandidate, related_candidates
from relay_v02.talk_studio import TalkStudioWorld
from test_v02_a2 import until
from test_v02_dream_experience_memory import event
from test_v02_e0_broadcast import PRIVATE, close, ends, first_world
from test_v02_e9_automatic_talk import TalkProxy
from test_v02_e9_recall_runtime import say
from test_v02_e12_related_search import terms, uid


def item(name, label, *, kind="EXPERIENCE", world="fixture:overworld"):
    projection = dict(subject={"item":name}, kind=kind, skill="EAT", outcome="SUCCESS")
    return RecallCandidate(kind, projection, ("food",), (name,), skill="EAT",
        world=world, outcome="SUCCESS", identity=(uid(),uid()),
        local_subject_labels=((name,(label,)),) if label else ())


class FakeEncoder:
    identity, dimensions = "fixture-semantic-v1", 4

    def __init__(self):
        self.calls = []

    def encode(self, texts):
        self.calls.append(tuple(texts))
        return [[1, 0, 0, 0] if "bread" in text or text == "パンの記憶" else
                [0, 1, 0, 0] for text in texts]


def test_exact_kana_and_compound_never_query_approximate():
    rows = (item("apple","リンゴ"), item("golden_apple","金のリンゴ"),
            item("other","金のニンジン"))
    def no_query(*args,**kwargs):
        pytest.fail("semantic query on exact typed match")
    for phrase,expected in (("りんご", "apple"), ("ﾘﾝｺﾞ", "apple"),
                            ("金のりんご", "golden_apple"), ("金のリンゴを見た？","golden_apple")):
        picked=related_candidates(rows,terms(uid(),phrase),source_text=phrase,semantic=no_query)
        assert len(picked)==1 and picked[0].subjects==(expected,)
        assert picked[0].projection.get("retrieval_basis") in (None,"LEXICAL_CANDIDATE")


def test_cache_prepared_outside_talk_and_exact_grant_only(tmp_path):
    pytest.importorskip("numpy")
    sid,origin,current=uid(),uid(),uid()
    scope=ExperienceScope(sid,origin,1,"fixture:overworld",1)
    with memory(tmp_path,sid,seed={}) as db:
        bread=event(scope,skill="EAT",reason="OBSERVED_CONSUMPTION",target="bread")
        secret=event(scope,skill="EAT",reason="OBSERVED_CONSUMPTION",target="PRIVATE_bread")
        apple=event(scope,skill="EAT",reason="OBSERVED_CONSUMPTION",target="apple")
        for row in (bread,secret,apple):
            db._store(row,scope)
        refs=tuple((origin,x["event_id"]) for x in (bread,apple))
        grant=SharedContext(sid,"0"*64,refs)
        rows=db.recall_shared_candidates(grant,session_id=current)
        encoder=FakeEncoder()
        assert db.prepare_semantic_recall(rows,encoder)==3
        assert len(encoder.calls)==1 and len(encoder.calls[0])==3
        assert not any("PRIVATE" in x for x in encoder.calls[0])
        db.commit()
    with memory(tmp_path,sid) as db:
        rows=db.recall_shared_candidates(grant,session_id=current)
        encoder=FakeEncoder()
        assert db.prepare_semantic_recall(rows,encoder)==0
        assert not encoder.calls
        picked,=related_candidates(rows,terms(current,"パンの記憶"),source_text="パンの記憶",
                                  semantic=db.semantic_recall)
        assert picked.subjects==("bread",)
        assert picked.projection["retrieval_basis"]=="SEMANTIC_CANDIDATE"
        assert encoder.calls==[("パンの記憶",)]
        assert db._db.execute("SELECT count(*) FROM semantic_recall_vectors").fetchone()==(3,)
        # No vector lookup or source grant is inherited through an old cache.
        only_apple=db.recall_shared_candidates(replace(grant,experience_refs=refs[1:]),session_id=current)
        assert not related_candidates(only_apple,terms(current,"パンの記憶"),
                                     source_text="パンの記憶",semantic=db.semantic_recall)
        # Explicit type mismatch cannot be rescued by vector similarity.
        assert not related_candidates(rows,terms(current,"KNOWLEDGE パンの記憶"),
                                     source_text="パンの記憶",semantic=db.semantic_recall)


def craft(scope, at=None, *, valid=True):
    return event(scope,skill="CRAFT",reason="OBSERVED_CRAFT",target="oak_planks",at=at,
                 evidence={"before":1,"ack":2,"after":3,
                           "craft_quantities":[[1,0],[0,4] if valid else [1,8]]})


def test_dream_learns_only_reverified_measured_association_and_decay(tmp_path):
    sid,origin,review,current=uid(),uid(),uid(),uid()
    scope=ExperienceScope(sid,origin,1,"fixture:overworld",1)
    stamp=now()
    with memory(tmp_path,sid,seed={}) as db:
        a,b,invalid=craft(scope,stamp),craft(scope,stamp),craft(scope,stamp,valid=False)
        for record in (a,b,invalid):
            db._store(record,scope)
        originals={record["event_id"]:db.inspect(origin+":"+record["event_id"]) for record in (a,b,invalid)}
        assert not db._db.execute("SELECT * FROM memory_association_evidence").fetchall()
        while choices:=db.dream_candidates(review,1):
            assert db.review_dream_experiences(choices,review,1)
            assert not db.review_dream_experiences(choices,review,1)
        evidence=db._db.execute("SELECT * FROM memory_association_evidence").fetchall()
        assert len(evidence)==2
        assert {x[0] for x in evidence}=={origin+":"+a["event_id"],origin+":"+b["event_id"]}
        grant=SharedContext(sid,"0"*64,((origin,a["event_id"]),(origin,b["event_id"])),experience_context=True)
        granted=db.recall_shared_candidates(grant,session_id=current)
        later=(datetime.fromisoformat(stamp)+timedelta(days=30)).isoformat()
        assert association_weights(granted,evidence,stamp)=={("fixture:overworld","oak_log","oak_planks"):2.0}
        assert association_weights(granted,evidence,later)=={("fixture:overworld","oak_log","oak_planks"):1.0}
        assert tuple(association_weights(granted[:1],evidence,stamp).values())==(1.0,)
        assert not association_weights(granted,evidence,(datetime.fromisoformat(stamp)+timedelta(days=120)).isoformat())
        private=db.recall_shared_candidates(replace(grant,experience_context=False),session_id=current)
        assert not association_weights(private,evidence,stamp) and not association_weights((),evidence,stamp)
        replacement=list(evidence[0])
        replacement[2]="golden_apple"
        assert not association_weights(granted,[replacement],stamp)
        assert all(db.inspect(origin+":"+key)==original for key,original in originals.items())
        db.commit()
    with memory(tmp_path,sid) as db:
        assert len(db._db.execute("SELECT * FROM memory_association_evidence").fetchall())==2


def test_association_one_hop_semantic_threshold_world_and_not_identity():
    # Ranking unit fixture, not learned links: the preceding test exercises
    # the actual validated and persisted DREAM input/evidence path.
    seed,linked,other,foreign,last=(item("oak_log",""),item("oak_planks",""),item("stone",""),
                                    item("oak_planks","",world="other:overworld"),item("stick",""))
    weights={("fixture:overworld","oak_log","oak_planks"):1.0,
             ("fixture:overworld","oak_planks","stick"):9.0}
    rows=(seed,linked,other,foreign,last)
    scores=(.49,.32,.44,.45,.33)
    picked=select_semantic(rows,scores,weights)
    assert [row.identity for row in picked]==[seed.identity,linked.identity]
    assert [row.projection["retrieval_basis"] for row in picked]==["SEMANTIC_CANDIDATE","ASSOCIATIVE_CANDIDATE"]
    assert picked[0].subjects!=picked[1].subjects
    assert not select_semantic(rows,(.2,.2,.19,.15,.1),weights)
    assert linked.identity not in [row.identity for row in select_semantic(rows,scores,{})]
    assert not any("world" in candidate_text(row) for row in rows)



def test_ungranted_modifier_is_not_exact_identity():
    apple=item("apple","リンゴ")
    for phrase in ("金のリンゴ","金のリンゴを食べた？","golden apple","golden apple?"):
        picked,=related_candidates((apple,),terms(uid(),phrase),source_text=phrase)
        assert picked.subjects==("apple",)
        assert picked.projection["retrieval_basis"]=="LEXICAL_CANDIDATE"
    golden=item("golden_apple","金のリンゴ")
    for phrase in ("golden apple","golden_apple","金のリンゴ"):
        picked,=related_candidates((apple,golden),terms(uid(),phrase),source_text=phrase)
        assert picked.subjects==("golden_apple",)


def test_internal_candidate_markers_cannot_be_spoken():
    from relay_v02.shared_reply import parse_shared_utterance
    for speech in ("LEXICAL_CANDIDATE", "SEMANTIC_CANDIDATE", "ASSOCIATIVE_CANDIDATE",
                   '{"retrieval_basis":"fake"}'):
        assert parse_shared_utterance(dict(kind="OPEN",refs=[],speech=speech),
                                     (),talk=True) is None


def test_unpublished_dream_associations_recovered_with_review(tmp_path):
    pytest.importorskip("numpy")
    sid,origin,review,new=uid(),uid(),uid(),uid()
    scope=ExperienceScope(sid,origin,1,"fixture:overworld",1)
    with memory(tmp_path,sid,seed={}) as db:
        db._store(craft(scope),scope)
        sources=db.dream_candidates(review,4)
        assert db.review_dream_experiences(sources,review,4)
        assert db._db.execute("SELECT count(*) FROM memory_association_evidence").fetchone()==(1,)
        db.commit()
    with memory(tmp_path,sid) as db:
        # TALK may occur before the next DREAM; recovery cannot leak a
        # link whose source was not present in the restored generation.
        db.prepare_semantic_recall((),FakeEncoder(),session_id=new,generation=4)
        assert db._db.execute("SELECT count(*) FROM memory_association_evidence").fetchone()==(0,)
        recovered=db.dream_candidates(new,4)
        assert len(recovered)==1 and recovered[0].record_id==sources[0].record_id
        assert db.review_dream_experiences(recovered,new,4)
        assert db._db.execute("SELECT count(*) FROM memory_association_evidence").fetchone()==(1,)
        db.commit()

@pytest.mark.skipif(not os.environ.get("RELAY_E13_TEST_MODEL"),reason="explicit local CPU model required")
def test_real_bekko_on_runtime_selected_talk_no_labels(monkeypatch,tmp_path):
    directory=Path(os.environ["RELAY_E13_TEST_MODEL"])
    monkeypatch.setenv("RELAY_BEKKO_MODEL_DIR",str(directory))
    class Model(TalkProxy):
        def __init__(self):
            super().__init__(segments=1)
            self.order=[]

        async def select(self,prompt,identifiers):
            assert "shared_experience" not in json.loads(prompt)
            self.order.append("L1")
            return await super().select(prompt,identifiers)

        async def reply(self,request):
            self.order.append("L2")
            assert request.recall_kind=="RELATED" and not request.recall_available
            data=json.loads(request.prompt)
            row,=data["shared_experience"]
            assert row["subject"]=={"item":"bread"}
            assert row["retrieval_basis"]=="SEMANTIC_CANDIDATE"
            assert PRIVATE not in request.prompt and row["epistemic_status"]=="REMEMBERED"
            wire=reply_payload(request,model="mock",max_tokens=256)
            assert shared_talk_soul(wire["messages"][0]["content"])[0]=="わたしはリルム。"
            assert "retrieval similarity is not identity" in wire["messages"][0]["content"]
            return say(request,"前にパンを食べたかな？",basis="UNKNOWN")
    async def scenario():
        root=tmp_path/"self"
        sid=create(root,"わたしはリルム。",[PRIVATE])
        origin=await first_world(root)
        body=TalkStudioWorld("test",SharedContext(sid,restore(root).soul.version,(origin,),
            relationship_scope="private-studio:test"))
        model=Model()
        stop,ready=asyncio.Event(),asyncio.get_running_loop().create_future()
        task=asyncio.create_task(start(root,model,body,stop,ready.set_result))
        finished,_=await asyncio.wait((ready,task),timeout=20,return_when=asyncio.FIRST_COMPLETED)
        if task in finished:
            await task
        assert ready in finished
        session=ready.result()
        try:
            assert session.memory.semantic_recall_ready
            calls=[]
            original=session.memory.semantic_recall
            def counted(*args,**kw):
                calls.append(1)
                return original(*args,**kw)
            session.memory.semantic_recall=counted
            viewer=body.admit_viewer("同名")
            body.submit_comment(viewer,"前にパンは食べたかな？")
            await until(lambda:len(ends(session))==1)
            assert calls==[1] and model.order==["L1","L2"] and len(body.sent)==1
        finally:
            await close(stop,task)
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ("noop", "invalid"))
def test_runtime_dream_result_commits_link_only_when_accepted(tmp_path,monkeypatch,mode):
    from test_v02_dream_experience_runtime import run_sleep

    async def scenario():
        root=tmp_path/"self"
        sid=create(root,"わたしは学びたい。",[])
        origin=uid()
        scope=ExperienceScope(sid,origin,1,"minecraft:overworld",1)
        raw=craft(scope)
        ident=origin+":"+raw["event_id"]
        with memory(root,sid) as db:
            db._store(raw,scope)
            original=db.inspect(ident)
            db.commit()
        result=await run_sleep(root,monkeypatch,tmp_path/"dream.json",mode)
        saved=restore(root)
        with memory(root,sid) as db:
            rows=db._db.execute("SELECT evidence,material,product FROM memory_association_evidence").fetchall()
            assert rows==([(ident,"oak_log","oak_planks")] if mode=="noop" else [])
            assert db.inspect(ident)==original
            assert bool(result["ends"][0].get("dream_reviewed_experience_ids"))==(mode=="noop")
            assert saved.generation>0
    asyncio.run(scenario())


def test_learned_links_change_actual_query_only_with_granted_evidence(tmp_path):
    """Real durable DREAM source path + deterministic score fixture.

    The model-backed runtime and benchmark are separate; this isolates the
    graph effect and ensures we never inject a learned link in this fixture.
    """
    from math import sqrt

    pytest.importorskip("numpy")
    sid,origin,review,current=uid(),uid(),uid(),uid()
    scope=ExperienceScope(sid,origin,1,"fixture:overworld",1)
    class GraphEncoder:
        identity,dimensions="fixture-graph-v1",4
        def encode(self,texts):
            values=[]
            for text in texts:
                score=(1.0 if text=="木の記憶" else .41 if "CRAFT" in text
                       else .60 if "oak log" in text else .56 if "birch log" in text else .45)
                values.append([score,sqrt(max(0,1-score**2)),0,0])
            return values
    with memory(tmp_path,sid,seed={}) as db:
        raw=[]
        for name in ("oak_log","birch_log","oak_planks"):
            row=event(scope,skill="PLACE",reason="OBSERVED_PLACEMENT",
                      target=f"fixture:cell@1:0:64:0#{name}",
                      evidence={"before":1,"ack":2,"after":3,"classification_quantities":[[2,0],[1,1]]})
            raw.append(row)
        raw.append(craft(scope))
        for row in raw:
            db._store(row,scope)
        refs=tuple((origin,row["event_id"]) for row in raw)
        grant=SharedContext(sid,"0"*64,refs,experience_context=True)
        rows=db.recall_shared_candidates(grant,session_id=current)
        assert len(rows)==4 and all(row.subjects for row in rows)
        db.prepare_semantic_recall(rows,GraphEncoder())
        def search(eligible):
            return related_candidates(eligible,terms(current,"木の記憶"),source_text="木の記憶",
                                      semantic=db.semantic_recall)
        assert [r.subjects for r in search(rows)]==[("oak_log",),("birch_log",)]
        while choices:=db.dream_candidates(review,1):
            assert db.review_dream_experiences(choices,review,1)
        picked=search(rows)
        assert [r.subjects for r in picked]==[("oak_log",),("oak_planks",)]
        assert picked[1].projection["retrieval_basis"]=="ASSOCIATIVE_CANDIDATE"
        restricted=db.recall_shared_candidates(replace(grant,experience_refs=refs[:3]),session_id=current)
        assert [r.subjects for r in search(restricted)]==[("oak_log",),("birch_log",)]
        restricted=db.recall_shared_candidates(replace(grant,experience_context=False),session_id=current)
        assert all(r.projection["retrieval_basis"]!="ASSOCIATIVE_CANDIDATE" for r in search(restricted))


def test_missing_model_opts_out_before_optional_import(monkeypatch,tmp_path):
    monkeypatch.setenv("OPENVINO_TELEMETRY_OPTOUT","0")
    monkeypatch.setenv("HF_HUB_DISABLE_TELEMETRY","0")
    with pytest.raises(FileNotFoundError):
        BekkoCPU(tmp_path)
    assert os.environ["OPENVINO_TELEMETRY_OPTOUT"]=="1"
    assert os.environ["HF_HUB_DISABLE_TELEMETRY"]=="1"


def test_type_facet_is_bounded_secondary_evidence_not_independent_match():
    assert type_supported_score(.20, .9) == .20
    assert type_supported_score(.30, .30) == .30
    assert type_supported_score(.34, .9) == .34
    assert type_supported_score(.29, .39) == pytest.approx(.39)
    assert type_supported_score(.29, .9) == pytest.approx(.39)
