"""E12 automatic related evidence on the existing E9 TALK runtime."""

import asyncio
import json
import sqlite3

import pytest

from relay_v02.disclosure import SharedContext, grant_digest
from relay_v02.llama_talk_prompt import shared_talk_soul
from relay_v02.llama_think import reply_payload
from relay_v02.memory import memory
from relay_v02.storage import create, restore
from relay_v02.talk_recall import RecallQuery
from relay_v02.talk_studio import TalkStudioWorld
from relay_v02.think import parse_reply
from test_v02_a2 import until
from test_v02_e0_broadcast import PRIVATE, close, ends, first_world, running
from test_v02_e9_automatic_talk import TalkProxy


def say(request, text, *, refs=(), basis="UNKNOWN", claim=None, more=False):
    return json.dumps(dict(next="CONTINUE" if more else "END",
                           say=dict(kind="PAST_SELF" if basis=="OBSERVED" else "OPEN",
                                    refs=list(refs), speech=text, expression=None),
                           **({"claim":claim} if request.dialogue_claim_enabled else {})),
                      ensure_ascii=False)


def label_record(root, sid):
    # Explicit fixture of a player-visible name. This is not a product
    # translation table; without the source label, Japanese matching fails.
    with memory(root,sid) as db:
        ident, = db.import_external_knowledge([dict(
            source="PlayerGuide",domain="minecraft:fixture",topic="food",
            subjects=["bread"],labels={"subject":{"bread":["パン"]}},
            text="表示名称の記録",condition="ゲーム内の表示")])
        db.commit()
        return ident


@pytest.mark.parametrize(("phrase", "label", "matched"), [
    ("前にパン食べた？", True, True),
    ("前にパン食べた？", False, False),
    ("あの食事どうだった？", False, False),
    ("Did you eat some bread before?", False, True),
])
def test_recall_once_before_first_reply_and_actual_receipt_preserves_source(tmp_path, phrase, label, matched):
    class Model(TalkProxy):
        def __init__(self):
            super().__init__(segments=1)
            self.requests = []
            self.order = []

        async def select(self, prompt, identifiers):
            data = json.loads(prompt)
            assert "shared_experience" not in data and "recall" not in data
            self.order.append("L1")
            return await super().select(prompt, identifiers)

        async def reply(self, request):
            self.order.append("L2")
            self.requests.append(request)
            data = json.loads(request.prompt)
            assert not request.recall_available and request.recall_kind == "RELATED"
            assert data["perspective"]["self"] == {"source":"Soul"}
            assert data["perspective"]["speaker"]["alias"] == data["talk"]["target"]["audience"]["members"][0]["alias"]
            assert data["perspective"]["audience"]["kind"] == "INDIVIDUAL"
            assert PRIVATE not in request.prompt
            wire = reply_payload(request, model="mock", max_tokens=256)
            assert not any(row["properties"]["next"].get("const")=="RECALL"
                           for row in wire["response_format"]["schema"]["anyOf"])
            assert parse_reply(request, json.dumps(dict(next="RECALL",query=RecallQuery(
                "EXPERIENCE", subject="bread").as_dict()))) is None
            assert shared_talk_soul(wire["messages"][0]["content"])[0] == "わたしはリルム。"
            assert "first-person from Soul" in wire["messages"][0]["content"]
            if request.binding.speech.text == "こんにちは":
                assert request.recall_status == "NO_MATCH" and not request.shared_observations
                return say(request, "こんにちは。", basis="NONE")
            assert request.recall_status == ("MATCHED" if matched else "NO_MATCH")
            if not matched:
                assert not request.shared_observations
                return say(request,"どんな食事だったかな？")
            row, = request.shared_observations
            assert row.subject == (("item","bread"),) and row.temporal_scope == "HISTORICAL"
            assert row.observed_at is None and row.observed_level is None
            assert data["current"] == {"audience":"SHARED","interface_ready":1}
            return say(request,"前にパンを食べたよ。",basis="OBSERVED",refs=("exp:1",))

    async def scenario():
        root = tmp_path / "self"
        sid = create(root,"わたしはリルム。",[PRIVATE])
        origin = await first_world(root)
        known = (label_record(root,sid),) if label else ()
        body = TalkStudioWorld("test",SharedContext(
            sid, restore(root).soul.version, (origin,), relationship_scope="private-studio:test",
            knowledge_refs=known))
        model = Model()
        stop, task, session = await running(root,body,model)
        original = session.memory.recall_shared_candidates

        def count(*args,**kwargs):
            assert model.order[-1] == "L1"
            model.order.append("search")
            return original(*args,**kwargs)

        session.memory.recall_shared_candidates = count
        try:
            actor = body.admit_viewer("同名")
            body.submit_comment(actor,"こんにちは")
            await until(lambda: len(ends(session)) == 1)
            body.submit_comment(actor,phrase)
            await until(lambda: len(ends(session)) == 2)
            assert model.order == ["L1","search","L2","L1","search","L2"]
            assert len(model.requests) == 2
            assert [row.text for row in body.sent] == [
                "こんにちは。","前にパンを食べたよ。" if matched else "どんな食事だったかな？"]
            assert ends(session)[-1]["payload"]["talk_recall"]["kind"] == "RELATED"
        finally:
            await close(stop,task)
    asyncio.run(scenario())


@pytest.mark.parametrize("stage", ["before-retrieval","after-retrieval","after-generation"])
def test_revoke_before_or_after_search_prevents_speech_and_write(tmp_path, stage):
    class Model(TalkProxy):
        async def reply(self, request):
            assert stage == "after-generation" and request.recall_status == "NO_MATCH"
            body.revoke_viewer(handle)
            return say(request,"ありがとう。",basis="HEARD",
                claim=dict(attribute="名前",value="ナツ",quote="名前はナツ"))

    body = handle = None

    async def scenario():
        nonlocal body,handle
        root=tmp_path/"self"
        sid=create(root,"hello",[PRIVATE])
        origin=await first_world(root)
        grant=SharedContext(sid,restore(root).soul.version,(origin,),relationship_scope="private-studio:test")
        body=TalkStudioWorld("test",grant)
        model=Model(segments=1)
        stop,task,session=await running(root,body,model)
        calls=[]
        old=session.memory.recall_shared_candidates
        begin=body.begin_talk

        def start(binding,ref):
            result=begin(binding,ref)
            if result and stage=="before-retrieval":
                body.revoke_viewer(handle)
            return result

        def spy(*a,**kw):
            calls.append(1)
            result=old(*a,**kw)
            if stage=="after-retrieval":
                body.revoke_viewer(handle)
            return result

        body.begin_talk=start
        session.memory.recall_shared_candidates=spy
        try:
            handle=body.admit_viewer("same")
            body.submit_comment(handle,"名前はナツです")
            await until(lambda:len(ends(session))==1)
            assert len(calls)==int(stage!="before-retrieval")
            assert not body.sent
            assert ends(session)[0]["payload"]["reason"]=="TALK_INTERRUPTED"
            assert not session.memory._db.execute(
                "SELECT id FROM records WHERE id LIKE 'dialogue:%'"
            ).fetchall()
        finally:
            await close(stop,task)
    asyncio.run(scenario())


def test_recall_first_segment_claim_uses_original_accepted_viewer_source(tmp_path):
    class Model(TalkProxy):
        async def reply(self, req):
            assert req.recall_status=="NO_MATCH" and req.dialogue_claim_enabled
            return say(req,"教えてくれてありがとう",basis="HEARD",
                       claim=dict(attribute="名前",value="ナツ",quote="名前はナツ"))

    async def scenario():
        root=tmp_path/"self"
        sid=create(root,"hello",[PRIVATE])
        origin=await first_world(root)
        world=TalkStudioWorld("test", SharedContext(
            sid,restore(root).soul.version,(origin,),relationship_scope="private-studio:test"))
        stop,task,session=await running(root,world,Model(segments=1))
        try:
            actor=world.admit_viewer("same")
            world.submit_comment(actor,"名前はナツです")
            await until(lambda: len(ends(session))==1)
            assert len(world.sent)==1 and ends(session)[0]["payload"]["dialogue_claim"]=="ACCEPTED"
            assert session.memory._db.execute("SELECT COUNT(*) FROM records WHERE id LIKE 'dialogue:%'").fetchone()==(1,)
        finally:
            await close(stop,task)
    asyncio.run(scenario())


def test_dynamic_state_grant_does_not_approve_replaced_value(tmp_path):
    async def scenario():
        root=tmp_path/"self"
        sid=create(root,"hello",["approved understanding",PRIVATE])
        await first_world(root)
        state=restore(root)
        row=state.understanding.entries[0]
        allowed={name:row[name] for name in ("id","text","lenses","epistemic_status")}
        grant=SharedContext(sid,state.soul.version,
            understanding_refs=((row["id"],grant_digest(allowed)),),
            relationship_scope="private-studio:test")

        class Model(TalkProxy):
            async def select(self,prompt,identifiers):
                # State changed after the owner authorized its previous digest,
                # but before the selected TALK acquires the evidence snapshot.
                runtime.individual.understanding.entries[0]["text"]="new private value"
                return await super().select(prompt,identifiers)

            async def reply(self,req):
                assert req.recall_status=="NO_MATCH" and not req.recall_facts
                assert "new private value" not in req.prompt and PRIVATE not in req.prompt
                return say(req,"そこは思い出せないな。")

        world=TalkStudioWorld("test",grant)
        stop,task,runtime=await running(root,world,Model(segments=1))
        try:
            actor=world.admit_viewer("same")
            world.submit_comment(actor,"UNDERSTANDING")
            await until(lambda:len(ends(runtime))==1)
            assert world.sent[0].text=="そこは思い出せないな。"
        finally:
            await close(stop,task)
    asyncio.run(scenario())


def test_continuation_reuses_snapshot_and_defer_has_no_lookup(tmp_path):
    class Model(TalkProxy):
        async def select(self,prompt,identifiers):
            assert "shared_experience" not in json.loads(prompt)
            return await super().select(prompt,identifiers)

        async def reply(self,req):
            self.replies.append(req)
            row,=req.shared_observations
            assert row.subject==(("item","bread"),)
            assert req.recall_status=="MATCHED" and not req.recall_available
            # Exactly one inference per transmitted segment. Prior text remains
            # dialogue, never a new observed experience.
            return say(req,"パンを食べたよ。" if not req.talk_prior else "覚えているよ。",
                       basis="OBSERVED",refs=("exp:1",),more=not req.talk_prior)

    async def scenario():
        root=tmp_path/"self"
        sid=create(root,"私はリルム。",[PRIVATE])
        origin=await first_world(root)
        world=TalkStudioWorld("test",SharedContext(sid,restore(root).soul.version,(origin,)))
        model=Model(segments=2)
        stop,task,session=await running(root,world,model)
        calls=[]
        original=session.memory.recall_shared_candidates

        def spy(*a,**kw):
            calls.append(1)
            return original(*a,**kw)

        session.memory.recall_shared_candidates=spy
        try:
            actor=world.admit_viewer("same")
            model.defer=True
            world.submit_comment(actor,"bread")
            await until(lambda:bool(model.selects))
            assert not calls and not model.replies
            model.defer=False
            world.submit_comment(actor,"bread experience")
            await until(lambda:len(ends(session))==1 and len(world.sent)==2)
            assert len(calls)==1 and len(model.replies)==2
            assert model.replies[0].shared_observations==model.replies[1].shared_observations
            assert model.replies[0].binding==model.replies[1].binding
        finally:
            await close(stop,task)
    asyncio.run(scenario())


def test_sqlite_error_is_unavailable_not_false_match(tmp_path):
    class Model(TalkProxy):
        async def reply(self, req):
            assert req.recall_status == "UNAVAILABLE"
            assert not req.shared_observations and not req.recall_available
            return say(req,"ちょっと思い出せないな。")

    async def scenario():
        root=tmp_path/"self"
        sid=create(root,"hello",[PRIVATE])
        origin=await first_world(root)
        world=TalkStudioWorld("test",SharedContext(sid,restore(root).soul.version,(origin,)))
        stop,task,session=await running(root,world,Model(segments=1))
        def unavailable(*a,**kw): raise sqlite3.OperationalError("synthetic unavailable")
        session.memory.recall_shared_candidates=unavailable
        try:
            actor=world.admit_viewer("same")
            world.submit_comment(actor,"bread")
            await until(lambda:len(ends(session))==1)
            assert len(world.sent)==1
        finally:
            await close(stop,task)
    asyncio.run(scenario())
