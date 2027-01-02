"""C1 field regressions through the real Runtime, authorization and CPU index.

The reply backend is a deterministic fixture unless explicitly testing the
pinned CPU embedding. No GPU or external service is needed.
"""
import asyncio
import json
import os
from dataclasses import replace

import pytest

from relay_v02.chat import Speech
from relay_v02.dialogue_memory import DialogueClaim
from relay_v02.disclosure import SharedContext
from relay_v02.memory import memory
from relay_v02.runtime import start
from relay_v02.semantic_recall import candidate_text
from relay_v02.shared_reply import TALK_SPEECH_CHARS, complete_talk_segment
from relay_v02.storage import create, restore
from relay_v02.talk_recall import RecallCandidate
from relay_v02.talk_studio import TalkStudioWorld
from relay_v02.think import parse_reply
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_c_walk_runtime import Flat, Trace
from test_v02_e0_broadcast import close, ends, running
from test_v02_e9_automatic_talk import TalkProxy
from test_v02_e9_conversation_repair import talk_request
from test_v02_e9_recall_runtime import say
from test_v02_outdoor_studio import Model, combined


def test_autonomous_topic_ack_suppresses_equivalent_changes_not_other_topics(tmp_path):
    async def scenario():
        root, game, studio, body = combined(tmp_path, move=False)
        model = Model()
        stop, task, session = await running(root, body, model)
        try:
            studio.admit_viewer("viewer")
            await session.perception.wait_through(game.publish())
            expected = (1, 1, 2, 2, 2, 2, 2, 2)
            for value, total in zip((16,16,20,20,16,16,20,20), expected, strict=True):
                game.hunger = value
                await session.perception.wait_through(game.publish())
                await until(lambda: len(studio.sent) >= total)
                await asyncio.sleep(.015)
                assert len(studio.sent) == total
            # Different relevant observed information remains eligible.
            game.health = 17
            await session.perception.wait_through(game.publish())
            await until(lambda:len(studio.sent)==3)
            assert [r.binding.talk.topic.terms for r in model.replies] == [
                ("BodyHunger",), ("BodyHunger",), ("BodyHealth",)]
            assert model.max_running == 1
        finally:
            await close(stop, task)
    asyncio.run(scenario())


@pytest.mark.parametrize("source,quote,valid", [
    ("今のリルムは誰？", "今のリルムは誰", False),
    ("今のリルムは誰？", "リルム", False),
    ("Who is ReLM?", "ReLM", False),
    ("名前はナナ。あなたは誰？", "名前はナナ", True),
    ("名前はナナ。私は誰？", "名前はナナ。", True),
])
def test_claim_whole_source_sentence_not_question_fragment(source, quote, valid):
    value = "ナナ" if "ナナ" in quote else "ReLM" if "ReLM" in quote else "リルム"
    assert DialogueClaim("name", value, quote).validate(Speech(1, source, "viewer", "route")) is valid


def test_actual_claim_correction_survives_question_and_attribute_language(tmp_path):
    async def scenario():
        sid = create(tmp_path, "わたしはリルム。", [])
        grant = SharedContext(sid, restore(tmp_path).soul.version, relationship_scope="private-studio:test")
        body = TalkStudioWorld("test", grant, max_segments=1)
        reports = [
            ("私の名前はナツ。", "name", "ナツ"),
            ("訂正するね。私の名前はナナ。", "name", "ナナ"),
            ("今のリルムは誰？", "identity", "リルム"),
            *[(f"好きな{attr}は{value}。", attr, value) for attr,value in (
                ("色","赤"), ("花","桜"), ("車","軽"), ("食事","パン"),
                ("本","漫画"), ("動物","猫"))],
        ]
        claims = {q: (a,v) for q,a,v in reports}
        class Backend(TalkProxy):
            async def reply(self, request):
                self.replies.append(request)
                q = request.binding.speech.text
                claim = None
                if q in claims:
                    attr,val = claims[q]
                    claim = dict(attribute=attr,value=val,quote=q.rstrip("？"))
                return say(request,"そうだね。",claim=claim)

        backend=Backend(segments=1)
        stop,task,session=await running(tmp_path,body,backend)
        try:
            actor=body.admit_viewer("same")
            for i,q in enumerate([*claims,"前に教えた私の名前、覚えてる？"],1):
                body.submit_comment(actor,q)
                await until(lambda:len(ends(session))>=i and len(body.sent)>=i)
            terminals = ends(session)
            assert terminals[0]["payload"]["dialogue_claim"]=="ACCEPTED"
            assert terminals[1]["payload"]["dialogue_claim"]=="ACCEPTED"
            assert terminals[2]["payload"]["dialogue_claim"]=="REJECTED"
            view=json.loads(backend.replies[-1].prompt)
            row=view["viewer_facts"][0]
            assert (row["attribute"],row["value"],row["corrected"])==("name","ナナ",True)
            assert row["source"]=="VIEWER_SELF_REPORT" and row["epistemic_status"]=="HEARD"
            assert "quote" not in row
            assert all(fact["attribute"] != "identity" for fact in view["viewer_facts"])
        finally:
            await close(stop,task)
    asyncio.run(scenario())


def test_complete_long_segment_and_unknown_past_share_single_typed_wire():
    first="前に教えてくれたことは、もう少し思い出してみたいな。"
    clipped=first+"言葉が途中で終わってしまうような文章を作って"*4
    clipped=clipped[:TALK_SPEECH_CHARS]
    assert len(clipped)>=96 and complete_talk_segment(clipped)==first
    raw=json.dumps(dict(next="END",say=dict(kind="UNKNOWN_PAST",refs=[],speech=clipped)))
    result=parse_reply(talk_request(),raw)
    assert result.text==first and result.reply_epistemic=="UNKNOWN"
    assert result.shared_utterance.model_speech==clipped
    assert not result.observation_refs
    assert parse_reply(talk_request(),raw.replace('"UNKNOWN_PAST"','"PAST_SELF"')) is None
    assert not complete_talk_segment("x"*TALK_SPEECH_CHARS)
    assert complete_talk_segment("いいね")== "いいね"
    full=("あ"*125)+"ね。"
    assert complete_talk_segment(full)==full


def test_semantic_index_text_contains_only_granted_meaning():
    exp=RecallCandidate("EXPERIENCE",{"kind":"EXPERIENCE","skill":"LOOK","observed_level":"minecraft:fixture"},
                       ("exploration",),(),skill="LOOK",world="minecraft:fixture")
    knowledge=RecallCandidate("KNOWLEDGE",{"kind":"KNOWLEDGE","source":"PlayerGuide","text":"パンは食べられる。",
                                    "condition":"ゲーム内表示","domain":"minecraft:fixture"},
                              ("food",),("bread",))
    assert all(v in candidate_text(exp) for v in ("LOOK","周囲を見る","体験","minecraft:fixture"))
    assert all(v in candidate_text(knowledge) for v in ("手引き","PlayerGuide","パンは食べられる","ゲーム内表示"))
    exp=replace(exp,projection={"kind":"EXPERIENCE","skill":"LOOK"})
    assert "minecraft:fixture" not in candidate_text(exp)


@pytest.mark.skipif(not os.environ.get("RELAY_E13_TEST_MODEL"), reason="pinned local CPU model required")
def test_natural_lookup_and_player_guide_actual_cpu_runtime(monkeypatch,tmp_path):
    monkeypatch.setenv("RELAY_BEKKO_MODEL_DIR",os.environ["RELAY_E13_TEST_MODEL"])
    async def scenario():
        sid=create(tmp_path,"わたしはリルム。",[])
        body,backend=Flat(look=True,move=False),Trace(choose="LOOK")
        stop,task,session=await started(tmp_path,backend,body)
        try:
            await until(lambda:len(ends(session))>=1)
            row=next(e for e in ends(session) if e["payload"]["operation"]=="LOOK")
            assert row["payload"]["outcome"]=="SUCCESS"
            origin=session.session_id,row["event_id"]
        finally:
            await close(stop,task)
        with memory(tmp_path,sid) as db:
            item,=db.import_external_knowledge([dict(source="PlayerGuide",domain="minecraft:fixture",topic="food",
                subjects=["bread"],labels={"subject":{"bread":["パン"]}},text="パンは食べることができる。",condition="ゲーム内の表示")])
            db.commit()
        grant=SharedContext(sid,restore(tmp_path).soul.version,(origin,),
            relationship_scope="private-studio:test",knowledge_refs=(item,),experience_context=True)
        body=TalkStudioWorld("test",grant,max_segments=1)
        class Backend(TalkProxy):
            async def reply(self,request):
                self.replies.append(request)
                return say(request,"そうだったかな？")
        backend=Backend(segments=1)
        stop=asyncio.Event()
        ready=asyncio.get_running_loop().create_future()
        task=asyncio.create_task(start(tmp_path,backend,body,stop,ready.set_result))
        done,_=await asyncio.wait((ready,task),timeout=60,return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            await task
        assert ready in done
        session=ready.result()
        try:
            assert session.memory.semantic_recall_ready
            actor=body.admit_viewer("viewer")
            questions=("さっきのマイクラで見ることを覚えてる？ 自分が実際にしたことを教えて。",
                       "LOOKの経験を教えて。",
                       "マイクラの手引きから知ったことがあれば、自分の体験と分けて話して。",
                       "KNOWLEDGE パンについて教えて。",
                       "明日の天気は？")
            for i,q in enumerate(questions,1):
                body.submit_comment(actor,q)
                await until(lambda:len(ends(session))>=i and len(body.sent)>=i)
            a,b,c,d,unrelated=backend.replies
            assert any(r.skill=="LOOK" for r in a.shared_observations)
            assert any(r.skill=="LOOK" for r in b.shared_observations)
            assert any(r.kind=="KNOWLEDGE" for r in c.recall_facts)
            assert any(r.kind=="KNOWLEDGE" for r in d.recall_facts)
            assert all(r.recall_status=="MATCHED" for r in backend.replies[:4])
            assert unrelated.recall_status=="NO_MATCH"
            assert not unrelated.shared_observations and not unrelated.recall_facts
        finally:
            await close(stop,task)
    asyncio.run(scenario())


def test_runtime_sends_only_completed_prefix_and_not_omitted_recent(tmp_path):
    async def scenario():
        sid=create(tmp_path,"わたしはリルム。",[])
        body=TalkStudioWorld("test",SharedContext(sid,restore(tmp_path).soul.version,
            relationship_scope="private-studio:test"),max_segments=1)
        complete="その出来事は思い出せないかな。もう一度教えてほしいな。"
        clipped=(complete+"まだ確認していないことについて続けて考えてみる"*8)[:TALK_SPEECH_CHARS]
        class Backend(TalkProxy):
            async def reply(self, request):
                self.replies.append(request)
                assert not request.shared_observations
                packet=json.loads(say(request,clipped))
                packet["say"]["kind"]="UNKNOWN_PAST"
                packet["recent"]={"heard":"過去の出来事について質問された",
                                  "replied":"未送信部分の要約を混ぜた"}
                return json.dumps(packet,ensure_ascii=False)
        backend=Backend(segments=1)
        stop,task,session=await running(tmp_path,body,backend)
        try:
            actor=body.admit_viewer("viewer")
            body.submit_comment(actor,"Robloxで一緒に過ごしたのを覚えてる？")
            await until(lambda:len(ends(session))==1 and len(body.sent)==1)
            assert body.sent[0].text==complete
            payload=ends(session)[0]["payload"]
            assert payload["reply_epistemic"]=="UNKNOWN" and payload["reply_observation_count"]==0
            assert payload["dialogue_recent"]["replies"]==[]
            assert payload["dialogue_recent"]["heard"]=="過去の出来事について質問された"
            event,= [e for e in session.individual.continuity.history if e["event_type"]=="SPEECH_SENT"]
            assert event["payload"]["text"]==complete and clipped not in event["payload"]["text"]
        finally:
            await close(stop,task)
    asyncio.run(scenario())
