"""Immediate same-Session recall and source-bound DREAM search cues."""
import asyncio
import json
import os
from dataclasses import replace

import pytest

from relay_v02.disclosure import SharedContext
from relay_v02.display_names import DisplayName
from relay_v02.memory import ExperienceScope, memory
from relay_v02.plugins import Ref
from relay_v02.semantic_recall import rare_overlap
from relay_v02.shared_reply import SharedObservation
from relay_v02.talk_recall import related_candidates
from relay_v02.think import DreamInput, parse_dream
from test_v02_dream_experience_memory import event
from test_v02_e12_related_search import terms, uid
from test_v02_e13_semantic_recall import FakeEncoder


def record(scope, subject="bread", **kwargs):
    return event(scope, skill="EAT", reason="OBSERVED_CONSUMPTION", target=subject,
                 evidence={"native_session":"n","before":1,"ack":2,"after":3,
                           "classification_quantities":[[12,1],[16,0]]}, **kwargs)


def test_fifo_new_granted_experience_recall_before_dream(tmp_path):
    pytest.importorskip("numpy")
    sid, session, old = uid(), uid(), uid()
    scope = ExperienceScope(sid, session, 1, "fixture:overworld", 1)
    old_scope = replace(scope, session_id=old)
    with memory(tmp_path, sid, seed={}) as db:
        grant = SharedContext(sid, "0"*64, experience_context=True, session_experiences=True)
        assert not db.recall_shared_candidates(grant, session_id=session)
        encoder = FakeEncoder()
        db.prepare_semantic_recall((), encoder, session_id=session, generation=1, disclosure=grant)

        async def exercise():
            writer = asyncio.create_task(db.consume())
            fresh, hidden = record(scope), record(old_scope, "PRIVATE_apple")
            try:
                with db.attributing(old_scope):
                    db.accept(hidden)
                with db.attributing(scope):
                    db.accept(fresh)
                await db.wait_checkpoint_prefix(db.checkpoint_prefix())
                original = db.inspect(session+":"+fresh["event_id"])
                rows = db.recall_shared_candidates(grant, session_id=session)
                assert len(rows) == 1
                assert rows[0].subjects == ("bread",)
                assert rows[0].projection["scope_relationship"] == "EARLIER_ACTION_CURRENT_STATE_UNVERIFIED"
                assert SharedObservation.from_projection("exp:1", rows[0].projection).view()["scope_relationship"] == (
                    "EARLIER_ACTION_CURRENT_STATE_UNVERIFIED")
                assert len(encoder.calls) == 1
                assert not any("PRIVATE" in t for call in encoder.calls for t in call)
                result = related_candidates(rows, terms(session,"パンの記憶"), source_text="パンの記憶",
                                            semantic=db.semantic_recall)
                assert result and result[0].subjects == ("bread",)
                assert encoder.calls[-1] == ("パンの記憶",)
                assert db.inspect(session+":"+fresh["event_id"]) == original
                assert db._db.execute("SELECT dream_generation FROM experience_index WHERE session_id=?",
                                      (session,)).fetchone() == (None,)
                assert not db.recall_shared_candidates(replace(grant, session_experiences=False), session_id=session)
                assert not db.recall_shared_candidates(grant, session_id=uid())
                exact = replace(grant, session_experiences=False, experience_refs=((session,fresh["event_id"]),))
                assert len(db.recall_shared_candidates(exact, session_id=session)) == 1
                assert len(db.recall_shared_candidates(exact, session_id=old)) == 1
                hidden_grant = replace(exact, experience_context=False)
                projected, = db.recall_shared_candidates(hidden_grant, session_id=session)
                assert "observed_level" not in projected.projection
                assert "observed_at" not in projected.projection
            finally:
                db.queue.put_nowait(None)
                await writer
        asyncio.run(exercise())


class CueEncoder:
    identity, dimensions = "cue-fixture-v1", 4
    def __init__(self):
        self.calls = []

    def encode(self, texts):
        self.calls.append(tuple(texts))
        return [[1,0,0,0] if t in {"軽食は何だった？","軽食は何だった?"} else
                [.25, .9682458366, 0, 0] if "bread" in t else
                [0,0,1,0] if "過去の行動" in t else [0,1,0,0]
                for t in texts]


def test_dream_cue_fallback_raw_scope_original_and_crash_recovery(tmp_path):
    pytest.importorskip("numpy")
    sid, origin, session = uid(), uid(), uid()
    scope = ExperienceScope(sid, origin, 1, "fixture:overworld", 1)
    cue = "軽食は何だった？"
    with memory(tmp_path, sid, seed={}) as db:
        bread, private = record(scope), record(scope, "PRIVATE_apple")
        for row in (bread, private):
            db._store(row,scope)
        identifier = origin+":"+bread["event_id"]
        raw = db.inspect(identifier)
        ref = (origin,bread["event_id"])
        grant = SharedContext(sid,"0"*64,(ref,),experience_context=True)
        rows = db.recall_shared_candidates(grant,session_id=session)
        encoder = CueEncoder()
        db.prepare_semantic_recall(rows, encoder, session_id=session, generation=4, disclosure=grant)
        assert not db.semantic_recall(rows,cue,limit=2)
        dreams = db.dream_candidates(session,4)
        source = DreamInput(Ref(sid,session,uid(),uid()),1,2,0,frozenset(),"{}",
                            experience_refs=tuple((f"exp:{i+1}",row) for i,row in enumerate(dreams)))
        alias = next(key for key,row in source.experience_refs if row.record_id==identifier)
        result = dict(evaluated_ids=[], evaluated_experience_refs=list(dict(source.experience_refs)),
                      changes=[], recall_cues=[{"ref":alias,"cues":[cue]}])
        reply = parse_dream(source,json.dumps({"result":result}))
        assert reply and reply.recall_cues == ((alias,(cue,)),)
        for malformed in ([{"ref":"exp:9","cues":[cue]}],
                          [{"ref":alias,"cues":[cue,cue]}],
                          [{"ref":alias,"cues":["\nsecret"]}],
                          [{"ref":alias,"cues":[cue]}]*2):
            assert parse_dream(source,json.dumps({"result":{**result,"recall_cues":malformed}})) is None
        cues = ((identifier,(cue,)),)
        assert not db.review_dream_experiences(dreams,session,4,recall_cues=(("unknown",(cue,)),))
        assert db.review_dream_experiences(dreams,session,4,recall_cues=cues)
        # The ordinary DREAM terminal passes through the FIFO writer.
        terminal = event(replace(scope,session_id=session),skill="DREAM",reason="DREAM_UNCHANGED",target="rest:1")
        db._store(terminal,replace(scope,session_id=session))
        assert cue in encoder.calls[-1]
        candidate, = db.semantic_recall(rows,cue,limit=2)
        assert candidate.identity == ref and candidate.projection["retrieval_basis"]=="DREAM_CUE_CANDIDATE"
        assert cue not in json.dumps(candidate.projection,ensure_ascii=False)
        assert db.inspect(identifier) == raw
        assert not db.semantic_recall(db.recall_shared_candidates(replace(grant,experience_context=False),
                                                                  session_id=session),cue,limit=2)
        assert not db.semantic_recall(db.recall_shared_candidates(replace(grant,experience_refs=()),
                                                                  session_id=session),cue,limit=2)
        direct, = related_candidates(rows,terms(session,"bread"),source_text="bread",semantic=db.semantic_recall)
        assert direct.identity == ref and direct.projection.get("retrieval_basis") != "DREAM_CUE_CANDIDATE"
        # Invalid digest cannot resurrect stale or modified source metadata.
        db._db.execute("UPDATE memory_recall_cues SET digest='tampered'")
        assert not db.semantic_recall(rows,cue,limit=2)
        db.commit()
    with memory(tmp_path,sid) as db:
        db.dream_candidates(uid(),4)
        assert not db._db.execute("SELECT * FROM memory_recall_cues").fetchall()
        assert db.inspect(identifier) == raw


@pytest.mark.parametrize(("skill","reason","pairs","expect"), [
    ("DIG","OBSERVED_BLOCK_REMOVAL",[["block","oak_log"]],("oak_log",)),
    ("PICKUP","OBSERVED_PICKUP",[["item","oak_log"]],("oak_log",)),
    ("LOOK","OBSERVED_FOCUS",[["entity","salmon"],["block","sand"]],("salmon","sand")),
    ("HARVEST","OBSERVED_HARVEST",[["crop","carrot"]],("carrot",)),
    ("DIG","OBSERVED_BLOCK_REMOVAL",[["entity","salmon"]],()),
    ("HARVEST","OBSERVED_HARVEST",[["crop","unknown"]],()),
])
def test_observed_subjects_never_guess_opaque_target(tmp_path, skill,reason,pairs,expect):
    sid, origin, current=uid(),uid(),uid()
    scope=ExperienceScope(sid,origin,1,"fixture:overworld",1)
    with memory(tmp_path,sid,seed={}) as db:
        raw=event(scope,skill=skill,reason=reason,target="opaque-private-token",
            evidence={"native_session":"fixture-native","before":1,"ack":2,"after":3,"observed_types":pairs})
        db._store(raw,scope)
        for role,subject in pairs:
            db._store(dict(event_type="DISPLAY_NAMES_OBSERVED",session_id=origin,event_id=uid(),sequence=3,observed_at=3,
                names=(DisplayName("fixture:1","block" if role=="crop" else role,subject,"ja","対象","REGISTRY_LANGUAGE"),)),scope)
        grant=SharedContext(sid,"0"*64,((origin,raw["event_id"]),),experience_context=True)
        row,=db.recall_shared_candidates(grant,session_id=current)
        assert set(row.subjects)==set(expect)
        shared=SharedObservation.from_projection("exp:1",row.projection)
        assert {name for _,name in shared.observed_types}==set(expect)
        assert "opaque-private-token" not in json.dumps(shared.view())
        assert db.inspect(origin+":"+raw["event_id"])["payload"]==raw


def test_rare_corpus_weight_is_bounded_and_favors_specificity():
    exact, general = rare_overlap("希少な赤りんご", ["希少な赤りんご","一般的なりんご"])
    assert 0 <= general < exact <= 1



def test_incremental_knowledge_uses_exact_import_grant(tmp_path):
    from relay_v02.external_knowledge import normalize, record_key

    pytest.importorskip("numpy")
    sid, session=uid(),uid()
    claim=dict(source="PlayerGuide",domain="fixture:1",topic="food",subjects=["bread"],
               text="パンの作り方を教わった",condition="未確認")
    ident=record_key(normalize(claim,sid))
    with memory(tmp_path,sid,seed={}) as db:
        grant=SharedContext(sid,"0"*64,knowledge_refs=(ident,))
        encoder=FakeEncoder()
        db.prepare_semantic_recall((),encoder,session_id=session,disclosure=grant)
        assert db.import_external_knowledge([claim]) == (ident,)
        assert len(encoder.calls)==1
        assert db.import_external_knowledge([claim]) == (ident,)
        db.import_external_knowledge([{**claim,"text":"PRIVATE_GUIDE"}])
        assert len(encoder.calls)==1
        row,=db.recall_shared_candidates(grant,session_id=session)
        assert row.kind=="KNOWLEDGE" and row.projection["verification"]=="UNVERIFIED"


@pytest.mark.skipif(not os.environ.get("RELAY_E13_TEST_MODEL"),reason="explicit local CPU model required")
def test_runtime_real_bekko_same_session_before_dream(tmp_path,monkeypatch):
    from relay_v02.runtime import start
    from relay_v02.storage import create, restore
    from relay_v02.talk_studio import TalkStudioWorld
    from test_v02_a2 import until
    from test_v02_e0_broadcast import close, ends
    from test_v02_e9_automatic_talk import TalkProxy
    from test_v02_e9_recall_runtime import say

    monkeypatch.setenv("RELAY_BEKKO_MODEL_DIR",os.environ["RELAY_E13_TEST_MODEL"])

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
            row,=request.shared_observations
            assert row.subject == (("item","bread"),)
            assert row.scope_relationship=="EARLIER_ACTION_CURRENT_STATE_UNVERIFIED"
            assert row.retrieval_basis=="SEMANTIC_CANDIDATE"
            assert "PRIVATE" not in request.prompt
            return say(request,"前にパンを食べたよ。",basis="OBSERVED",refs=("exp:1",))

    async def scenario():
        root=tmp_path/"self"
        sid=create(root,"わたしはリルム。",[])
        granted=SharedContext(sid,restore(root).soul.version,experience_context=True,session_experiences=True)
        body=TalkStudioWorld("test",granted)
        model=Model()
        stop,ready=asyncio.Event(),asyncio.get_running_loop().create_future()
        task=asyncio.create_task(start(root,model,body,stop,ready.set_result))
        try:
            completed,_=await asyncio.wait((ready,task),timeout=20,return_when=asyncio.FIRST_COMPLETED)
            if task in completed:
                await task
            assert ready in completed
            session=ready.result()
            db=session.memory
            assert db.semantic_recall_ready
            scope=ExperienceScope(sid,session.perception.session_id,1,"fixture:overworld",1)
            hidden=record(replace(scope,session_id=uid()),"PRIVATE_bread")
            with db.attributing(replace(scope,session_id=hidden["session_id"])):
                db.accept(hidden)
            # Synthetic same-session physical outcome goes through the ordinary
            # writer. Runtime/TALK/actual CPU encoder are the real entry path.
            fresh=record(scope)
            with db.attributing(scope):
                db.accept(fresh)
            await db.wait_checkpoint_prefix(db.checkpoint_prefix())
            assert db._db.execute("SELECT dream_generation FROM experience_index WHERE id=?",
                                  (scope.session_id+":"+fresh["event_id"],)).fetchone()==(None,)
            speaker=body.admit_viewer("同名")
            body.submit_comment(speaker,"前にパンは食べたかな？")
            await until(lambda:len(ends(session))==1)
            assert model.order==["L1","L2"] and len(body.sent)==1
        finally:
            await close(stop,task)
    asyncio.run(scenario())



@pytest.mark.parametrize("raw", ['"false"', '"true"', '1', '0', '"yes"'])
def test_session_experiences_owner_flag_requires_toml_boolean(raw):
    import tomllib

    from relay_v02.studio_runner import StudioStartup

    fields=dict(world_id="fixture",self_id=uid(),soul_version="0"*64,automatic_talk=True)
    data=tomllib.loads("session_experiences = " + raw)
    with pytest.raises(ValueError):
        SharedContext(fields["self_id"],fields["soul_version"],session_experiences=data["session_experiences"])
    with pytest.raises(ValueError):
        StudioStartup.from_config({**fields,**data})


def test_session_experiences_owner_flag_default_false_and_explicit_true():
    import tomllib

    from relay_v02.studio_runner import StudioStartup

    fields=dict(world_id="fixture",self_id=uid(),soul_version="0"*64,automatic_talk=True)
    assert SharedContext(fields["self_id"],fields["soul_version"]).session_experiences is False
    assert StudioStartup.from_config(fields).grant().session_experiences is False
    for value in ("false","true"):
        data=tomllib.loads("session_experiences = " + value)
        assert StudioStartup.from_config({**fields,**data}).grant().session_experiences is (value=="true")
