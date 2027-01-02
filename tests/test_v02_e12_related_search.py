"""Typed post-selection lookup, scope and lexical label data (no LLM)."""

import json
import random
from dataclasses import replace
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest

from relay_v02.chat import Speech, SpeechBinding
from relay_v02.decision import Context
from relay_v02.disclosure import SharedContext
from relay_v02.external_knowledge import normalize
from relay_v02.memory import ExperienceScope, memory
from relay_v02.plugins import Ref
from relay_v02.state import Soul
from relay_v02.talk import Audience, TalkTarget, Topic
from relay_v02.talk_recall import RecallQuery, related_candidates, talk_search_terms
from test_v02_dream_experience_memory import event


def uid():
    return str(uuid4())


def guide(subjects, labels=None, *, domain="fixture:one", topic="food", text="Public display names."):
    row = dict(source="PlayerGuide",domain=domain,topic=topic,subjects=subjects,
               text=text,condition="A taught label, not verified experience.")
    if labels is not None:
        row["labels"] = labels
    return row


def fixture(db,sid,origin):
    sc=ExperienceScope(sid,origin,1,"fixture:overworld",1)
    rows=[
        (event(sc,skill="EAT",reason="OBSERVED_CONSUMPTION",target="bread",at="2026-01-01T00:00:00+00:00"),sc),
        (event(sc,skill="EAT",reason="OBSERVED_CONSUMPTION",target="apple",at="2026-01-02T00:00:00+00:00"),sc),
        (event(sc,skill="CRAFT",reason="OBSERVED_CRAFT",target="oak_planks",
               evidence={"before":1,"ack":2,"after":3,"craft_quantities":[[1,0],[0,4]]},
               at="2026-01-03T00:00:00+00:00"),sc),
        (event(sc,skill="DIG",reason="OBSERVED_BLOCK_REMOVAL",target="block:212:70:98",
               at="2026-01-04T00:00:00+00:00"),sc),
        (event(replace(sc,level="fixture:nether"),outcome="FAILED",reason="DESTINATION_BLOCKED",
               at="2026-01-05T00:00:00+00:00"),replace(sc,level="fixture:nether")),
        # A newer ungranted duplicate and unrelated raw private data.
        (event(sc,skill="EAT",reason="OBSERVED_CONSUMPTION",target="bread",at="2026-01-06T00:00:00+00:00"),sc),
        (event(sc,skill="EAT",reason="OBSERVED_CONSUMPTION",target="secret_item",at="2026-01-07T00:00:00+00:00"),sc),
    ]
    for ev,scope in rows:
        db._store(ev,scope)
    return tuple((origin,ev["event_id"]) for ev,_ in rows)


def binding(session, text, *, speaker=None, seq=4, response=None, route="fixture:studio"):
    speech=Speech(seq,text,speaker or uid(),route,response_to=response)
    return SpeechBinding(session,speech,TalkTarget(Topic.observed(speech.words),
        Audience("INDIVIDUAL",(speech.speaker,)),route))


def terms(session, text):
    return talk_search_terms(binding(session,text),[])[0]


def picks(rows,session,text):
    return related_candidates(rows,terms(session,text))


def assert_subject(row, target):
    assert target in row.subjects


def test_actual_grants_rank_before_limit_mixed_type_source_world_and_labels(tmp_path):
    sid,origin,current=uid(),uid(),uid()
    with memory(tmp_path,sid,seed={}) as db:
        refs=fixture(db,sid,origin)
        ids=db.import_external_knowledge([
            guide(["bread","apple"],{"subject":{"bread":["パン"],"apple":["リンゴ"]},
                  "kind":{"EXPERIENCE":["経験"],"KNOWLEDGE":["知識"]},
                  "skill":{"DIG":["掘る"],"MOVE":["進む"],"EAT":["食べる"]},
                  "outcome":{"FAILED":["失敗"]}}),
            guide(["oak_planks"],{"subject":{"oak_planks":["板材"]}},topic="material"),
            guide(["secret_item"],{"subject":{"secret_item":["秘密対象"]}},text="PRIVATE_SECRET"),
            guide(["other"],{"subject":{"other":["パン"]}},domain="foreign:one"),
        ])
        granted=SharedContext(sid,"0"*64,refs[:5],knowledge_refs=ids[:2],experience_context=True)
        rows=db.recall_shared_candidates(granted,session_id=current)
        assert len(rows)==7
        for phrase in ("bread","パン"):
            chosen=picks(rows,current,phrase)
            assert len(chosen)==2 and {r.kind for r in chosen}=={"EXPERIENCE","KNOWLEDGE"}
            assert all("bread" in r.subjects for r in chosen)
            assert all(r.timestamp!="2026-01-06T00:00:00+00:00" for r in chosen)
        for phrase,target in (("bread experience","bread"),("前にパンを食べた経験","bread"),
                              ("リンゴの経験","apple"),("板材の経験","oak_planks")):
            row,=picks(rows,current,phrase)
            assert row.kind=="EXPERIENCE"
            assert_subject(row,target)
        row,=picks(rows,current,"パンの知識")
        assert row.kind=="KNOWLEDGE" and row.projection["verification"]=="UNVERIFIED"
        row,=picks(rows,current,"前に進めなくなった失敗")
        assert row.skill=="MOVE" and row.outcome=="FAILED" and row.world=="fixture:nether"
        row,=picks(rows,current,"ブロックを掘った経験")
        assert row.skill=="DIG"
        # World and action selectors are matched, not substituted with a
        # different subject / past world or another reader's authorization.
        row,=picks(rows,current,"bread experience overworld")
        assert row.world=="fixture:overworld"
        for phrase in ("bread experience nether","bread experience craft","eat secret_item",
                       "秘密対象の経験","eat absent_item","food absent_item","こんにちは"):
            assert not picks(rows,current,phrase),phrase
        assert not db.recall_shared_candidates(replace(granted,self_id=uid()),session_id=current)
        same_session = [r for r in db.recall_shared_candidates(granted,session_id=origin) if r.kind=="EXPERIENCE"]
        assert len(same_session) == 5
        assert all(r.projection["scope_relationship"] == "EARLIER_ACTION_CURRENT_STATE_UNVERIFIED"
                   for r in same_session)
        # Stable order through arbitrarily reordered grants; no newer private
        # duplicate may displace a permitted result.
        rng=random.Random(17)
        for _ in range(100):
            order=list(refs[:5])
            rng.shuffle(order)
            k=list(ids[:2])
            rng.shuffle(k)
            other=db.recall_shared_candidates(replace(granted,experience_refs=tuple(order),knowledge_refs=tuple(k)),
                                               session_id=current)
            assert picks(other,current,"パンの経験")==picks(rows,current,"パンの経験")
        # Labels that collide across subjects are not a reliable concept
        # mapping. The direct typed canonical identifier still works.
        collision=db.recall_shared_candidates(replace(granted,knowledge_refs=(ids[0],ids[3])),
                                             session_id=current)
        assert not picks(collision,current,"パン")
        assert picks(collision,current,"bread experience")
        restricted=db.recall_shared_candidates(replace(granted,experience_context=False),session_id=current)
        assert all("observed_level" not in r.projection and "observed_at" not in r.projection
                   for r in restricted if r.kind=="EXPERIENCE")
        assert not any("PRIVATE_SECRET" in json.dumps(r.projection) for r in rows)
        # The old explicit typed query remains behaviorally exact, independent
        # of automatic lexical selection or the imported label representation.
        explicit=db.recall_shared(RecallQuery("EXPERIENCE",subject="bread"),granted,session_id=current)
        assert explicit==tuple(r.projection for r in rows if r.kind=="EXPERIENCE" and "bread" in r.subjects)


def test_no_translation_data_means_no_cross_language_guess(tmp_path):
    sid,origin,current=uid(),uid(),uid()
    with memory(tmp_path,sid,seed={}) as db:
        refs=fixture(db,sid,origin)
        grant=SharedContext(sid,"0"*64,refs[:5],experience_context=True)
        rows=db.recall_shared_candidates(grant,session_id=current)
        assert picks(rows,current,"bread experience")
        assert not picks(rows,current,"パンの経験")
        assert not picks(rows,current,"リンゴの経験")


@pytest.mark.parametrize("bad",[
    {"subject":{"not_granted":["term"]}},
    {"subject":{"bread":["x","x"]}},
    {"subject":{"bread":["\n"]}},
    {"skill":{"EAT":["a"]*9}},
    {"other":{"x":["a"]}},
    {"kind":{"SECRET":["hidden"]}},
    {"outcome":{"UNKNOWN":["unknown status"]}},
    {"topic":{"different":["topic"]}},
    {"world":{"fixture:wrong":["wrong scope"]}},
])
def test_external_label_metadata_is_typed_bounded_and_source_owned(bad):
    with pytest.raises(ValueError):
        normalize(guide(["bread"],bad),uid())


def test_mixed_retrieved_budget_and_snapshot_scope(tmp_path):
    sid,origin,current=uid(),uid(),uid()
    soul=Soul("わたしはリルム。一人称は「わたし」。")
    state=NS(self_id=sid,soul=soul,understanding=NS(revision=0),continuity=NS(history=[]))
    with memory(tmp_path,sid,seed={}) as db:
        refs=fixture(db,sid,origin)
        kid,=db.import_external_knowledge([guide(["bread"],{"subject":{"bread":["パン"]}})])
        grant=SharedContext(sid,soul.version,refs[:1],knowledge_refs=(kid,),experience_context=True)
        ctx=Context(state,NS(memory=db,perception=NS(session_id=current,get=lambda key:NS(state=NS(value=1)))),
                    disclosure=grant)
        b=binding(current,"パン")
        snap=ctx.retrieve_related_talk(b)
        ref=Ref(sid,current,uid(),uid())
        assert len(snap.observations)==len(snap.facts)==1
        full=ctx.compile_reply(b,ref,4096,talk_recall=snap,talk_remaining=2)
        assert full.recall_status=="MATCHED"
        assert len(full.shared_observations)+len(full.recall_facts)==2
        assert not full.recall_available
        assert json.loads(full.prompt)["perspective"]["self"]["source"]=="Soul"
        assert "labels" not in full.prompt
        # At a lower budget one family may be omitted; a retained observation
        # must still have MATCHED status. No unpresented ref may validate.
        one_found=omitted_found=False
        for limit in range(len(full.prompt), 250, -4):
            try:
                result=ctx.compile_reply(b,ref,limit,talk_recall=snap,talk_remaining=2)
            except Exception as exc:
                assert type(exc).__name__=="ThinkInputBudget"
                break
            n=len(result.shared_observations)+len(result.recall_facts)
            assert result.recall_status==("MATCHED" if n else "OMITTED")
            assert len(result.prompt)<=limit
            one_found |= n==1
            omitted_found |= n==0
        assert one_found and omitted_found
        # A different speaker, new source, or altered disclosure cannot
        # reuse a selection's evidence even if the text is identical.
        with pytest.raises(ValueError):
            ctx.compile_reply(binding(current,"パン"),ref,4096,talk_recall=snap)
        ctx.disclosure=replace(grant,knowledge_refs=())
        with pytest.raises(ValueError):
            ctx.compile_reply(b,ref,4096,talk_recall=snap)


def test_recent_terms_only_correlated_same_viewer_and_never_create_match(tmp_path):
    sid,origin,current,viewer=uid(),uid(),uid(),uid()
    delivered=uid()
    history=[
        dict(session_id=current,event_id=uid(),event_type="SPEECH_CONTACT_OBSERVED",source="Perception",
             payload=dict(route="fixture:studio",target=viewer,speech_sequence=1,text="bread")),
        dict(session_id=current,event_id=uid(),event_type="SPEECH_SENT",source="Execution",
             payload=dict(route="fixture:studio",target=viewer,speech_sequence=1,text="actual reply",request_id=delivered)),
    ]
    b=binding(current,"apple",speaker=viewer,response=delivered)
    primary,prior=talk_search_terms(b,history)
    assert primary=={"apple"} and prior=={"bread"}
    with memory(tmp_path,sid,seed={}) as db:
        refs=fixture(db,sid,origin)
        rows=db.recall_shared_candidates(SharedContext(sid,"0"*64,refs[:2]),session_id=current)
        row,=related_candidates(rows,primary,prior)
        assert_subject(row,"apple")
        assert not related_candidates(rows,terms(current,"no_match"),prior)
        assert talk_search_terms(binding(current,"apple",speaker=uid(),response=delivered),history)[1]==set()
        assert talk_search_terms(binding(current,"apple",speaker=viewer,route="fixture:other",response=delivered),history)[1]==set()
