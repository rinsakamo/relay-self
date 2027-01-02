"""E15 direct TALK proposal, provenance and independent claim validation."""
import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.disclosure import SharedContext
from relay_v02.llama_think import reply_payload
from relay_v02.memory import ExperienceScope, memory
from relay_v02.think import parse_reply
from test_v02_a2 import until
from test_v02_e0_broadcast import SOUL, close, ends, running
from test_v02_e9_automatic_talk import TalkProxy, make_world, uid
from test_v02_e9_conversation_repair import observed, talk_request


def packet(kind, refs, speech="そうだったかな？", *, expression=False, claim=False):
    ground = list(refs) if kind == "PAST_SELF" else [kind, *refs]
    say = dict(ground=ground, speech=speech)
    if expression:
        say["expression"] = None
    return dict(next="END", say=say, **({"claim": None} if claim else {}))


def talk_schema(source):
    schema = reply_payload(source, model="fixture", max_tokens=256)["response_format"]["schema"]
    return next(branch["properties"]["say"] for branch in schema["anyOf"]
                if "say" in branch["properties"])


@pytest.mark.parametrize("number", [0, 1, 2])
def test_exhaustive_talk_lane_and_exact_parser(number):
    facts = tuple(replace(observed(), ref=f"exp:{i+1}") for i in range(number))
    source = talk_request(observations=facts)
    choices = talk_schema(source)["properties"]["ground"]["enum"]
    grounds = ([], ["exp:1"], ["exp:2"], ["exp:1", "exp:2"], ["exp:2", "exp:1"],
               ["exp:1", "exp:1"], ["exp:3"], ["knowledge:1"], ["OPEN"], ["UNKNOWN_PAST"],
               ["OPEN", "exp:1"], ["UNKNOWN_PAST", "OPEN"], ["UNKNOWN_VIEWER"], ["viewer:1"],
               ["PAST_SELF"], ["INVALID"], "OPEN", [1], [None])
    for ground in grounds:
        doc = dict(next="END", say=dict(ground=ground, speech="そうだったかな？"))
        actual = parse_reply(source, json.dumps(doc))
        valid_refs = (type(ground) is list and bool(ground) and len(ground)==len(set(ground))
                      and set(ground)<={r.ref for r in facts})
        should_pass = valid_refs or ground in (["OPEN"], ["UNKNOWN_PAST"])
        assert bool(actual)==should_pass
        assert (ground in choices)==should_pass
        if actual:
            expect_kind = "PAST_SELF" if valid_refs else ground[0]
            assert actual.shared_utterance.talk_kind==expect_kind
            assert not actual.shared_utterance.audit_view()["model_speech_verified"]


@pytest.mark.parametrize("speech", [
    "泳いだこと、まだ思い出せないかな。",
    "海の話をしてくれたんだね。",
    "前に教えてくれた名前、ナツだったかな？",
    "泳ぐなら魚のいる場所も見てみたいな。",
    "なんだか今は安心しているよ。",
    "木から板材を作れるんだよね。",
    "ねえ、今度一緒に冒険してみない？",
    "もし宇宙に行ったら、星に手を振りたいな。",
    "わたしはリルムだよ。",
    "ナナだね、よろしくね。",
    "I cannot recall that firsthand.",
])
def test_open_natural_words_verbatim(speech):
    result = parse_reply(talk_request(), json.dumps(packet("OPEN", (), speech)))
    assert result is not None and result.text==speech
    assert not result.shared_utterance.observation_refs and result.reply_epistemic=="OPEN"


def test_required_lane_old_wire_and_semantic_limit():
    source = talk_request()
    assert parse_reply(source, json.dumps(packet("PAST_SELF", (), "海を泳いだよ。"))) is None
    assert parse_reply(source, json.dumps(packet("PAST_SELF", ("exp:1",), "海を泳いだよ。"))) is None
    bad = packet("OPEN", (), "昔のことは分からないよ。")
    bad["say"].update(scope="UNASSERTED", basis="UNKNOWN", purpose="ANSWER", language="ja")
    assert parse_reply(source, json.dumps(bad)) is None
    del bad["say"]["ground"]
    assert parse_reply(source, json.dumps(bad)) is None
    # Deliberately false natural wording under OPEN remains semantically
    # unchecked. Do not promote it into evidence or misreport as solved.
    result=parse_reply(source,json.dumps(packet("OPEN",(),"海を泳いだこと、覚えているよ。")))
    assert result is not None and not result.shared_utterance.audit_view()["model_speech_verified"]
    assert not result.observation_refs


def test_previous_self_speech_is_not_a_historical_world_event_even_if_granted(tmp_path):
    sid, origin, new, event_id = uid(), uid(), uid(), uid()
    scope = ExperienceScope(sid, origin, 1, "fixture:world", 1)
    event = dict(session_id=origin, event_id=event_id, event_type="SPEECH_SENT",
                 source="Execution", accepted_at="2026-12-28T00:00:00+00:00",
                 payload=dict(target="viewer", text="海で泳いだことがあるよ。"))
    with memory(tmp_path, sid, seed={}) as db:
        db._store(event, scope)
        assert db.inspect(origin+":"+event_id)["payload"] == event  # the actual utterance occurred
        grant = SharedContext(sid, "0"*64, ((origin,event_id),), experience_context=True)
        assert not db.recall_shared_candidates(grant, session_id=new)
        assert not db.disclosed_experiences(grant.experience_refs, session_id=new)


def test_actual_runtime_drops_invalid_evidence_then_next_natural_message(tmp_path):
    class Model(TalkProxy):
        async def reply(self, request):
            self.replies.append(request)
            if request.binding.speech.text == "海で泳いだ？":
                return json.dumps(packet("PAST_SELF", (), "泳いだよ。",
                                         expression=True, claim=request.dialogue_claim_enabled))
            return json.dumps(packet("OPEN", (), "今は思い出せないな。",
                                     expression=True, claim=request.dialogue_claim_enabled))

    async def case():
        root = tmp_path/"self"
        _, body = make_world(root)
        model = Model(segments=1)
        stop, task, session = await running(root, body, model)
        try:
            viewer = body.admit_viewer("同名")
            body.submit_comment(viewer, "海で泳いだ？")
            await until(lambda: len(ends(session))==1)
            assert not body.sent and ends(session)[0]["payload"]["reason"]=="NO_TALK_REPLY"
            body.submit_comment(viewer, "覚えていない？")
            await until(lambda: len(body.sent)==1 and len(ends(session))==2)
            assert [out.text for out in body.sent]==["今は思い出せないな。"]
            assert len(model.replies)==2  # no retry/retrieval generation added
        finally:
            await close(stop, task)
    asyncio.run(case())


def test_only_issued_open_or_experience_fields_and_knowledge_cannot_claim_history():
    from relay_v02.shared_reply import SharedRecallFact
    from relay_v02.talk import talk_perspective

    source=talk_request()
    fact=SharedRecallFact("KNOWLEDGE","海に魚がいるという手引き。","REMEMBERED","UNKNOWN","Oracle",
                          verification="UNVERIFIED",subjects=("fish",))
    doc=json.loads(source.prompt)
    doc["perspective"]=talk_perspective(source.binding.talk,source.binding.speech.speaker)
    doc["recall"]={"available":False,"kinds":[],"level_filter":False,"kind":"RELATED","status":"MATCHED"}
    doc["shared_knowledge"]=[fact.view()]
    source=replace(source,prompt=json.dumps(doc),recall_kind="RELATED",recall_status="MATCHED",recall_facts=(fact,))
    assert talk_schema(source)["properties"]["ground"]["enum"]==[["UNKNOWN_PAST"], ["OPEN"]]
    for refs in ([],["exp:1"],["knowledge:1"]):
        assert parse_reply(source,json.dumps(packet("PAST_SELF",refs,"泳いで魚を見たよ。"))) is None
    result=parse_reply(source,json.dumps(packet("OPEN",(),"手引きには魚がいるって書いてあったよ。")))
    assert result and not result.observation_refs and result.text.startswith("手引き")
    rendered=json.loads(reply_payload(source,model="fixture",max_tokens=256)["messages"][1]["content"])
    assert rendered=={k:v for k,v in doc.items() if k!="soul"}
    assert list(rendered)[:5]==["profile","talk","perspective","dialogue_scope","current"]
    assert list(rendered)[-1]=="speech" and list(rendered["shared_knowledge"][0])[:2]==["text","source"]


def test_actual_runtime_claim_independence_correction_and_viewer_isolation(tmp_path):
    from relay_v02.llama_talk_prompt import shared_talk_soul

    class Probe(TalkProxy):
        async def reply(self, request):
            self.replies.append(request)
            text=request.binding.speech.text
            assert request.dialogue_claim_enabled and not request.talk_prior
            assert request.talk_remaining>=2
            doc=packet("OPEN",(),"一緒に話そうね。",expression=True,claim=True)
            if text=="名前はナツです":
                # Semantically invalid speech: absent experience assertion.
                # Valid current-viewer claim should survive with no Body send
                # or CONTINUE. No visible host-generated replacement text.
                doc=packet("PAST_SELF",(),"経験したよ。",expression=True,claim=True)
                doc["next"]="CONTINUE"
                doc["claim"]={"attribute":"名前","value":"ナツ","quote":text}
            elif text=="名前はソラです":
                # Valid ordinary response and valid separate memory candidate.
                doc["claim"]={"attribute":"名前","value":"ソラ","quote":text}
            elif text=="私の名前、覚えてる？":
                val,=request.viewer_facts
                assert val.value=="ナツ" or val.value=="ソラ"
                projection=reply_payload(request,model="fixture",max_tokens=256)
                system,user=[m["content"] for m in projection["messages"]]
                assert shared_talk_soul(system)[0]==SOUL
                parsed=json.loads(user)
                original=json.loads(request.prompt)
                assert parsed=={k:v for k,v in original.items() if k!="soul"}
                assert list(parsed["viewer_facts"][0])[:4]==["subject","source","attribute","value"]
                assert "quote" not in parsed["viewer_facts"][0]
                doc["say"]["speech"]=val.value+"だったかな。"
            elif text=="名前はナナに訂正します":
                assert [v.value for v in request.viewer_facts]==["ナツ"]
                # Literal private formatting always fails speech; the exact
                # accepted source and independent viewer claim still bind.
                doc["say"]["speech"]="exp:1"
                doc["claim"]={"attribute":"名前","value":"ナナ","quote":text}
            elif text=="訂正した名前は？":
                val,=request.viewer_facts
                assert val.value=="ナナ" and val.corrected and val.quote=="名前はナナに訂正します"
                doc["say"]["speech"]="ナナだね。"
                # Invalid quote may not poison a good reply or overwrite name.
                doc["claim"]={"attribute":"名前","value":"ソラ","quote":"名前はソラです"}
            else:
                assert text=="私の方の名前は？"
                assert [v.value for v in request.viewer_facts]==["ソラ"]
                doc["say"]["speech"]="ソラだね。"
            return json.dumps(doc,ensure_ascii=False)

    async def scenario():
        root=tmp_path/"self"
        _, body=make_world(root)
        model=Probe(segments=2)
        stop,task,session=await running(root,body,model)
        try:
            a,b=body.admit_viewer("同名"),body.admit_viewer("同名")
            messages=[
                (a,"名前はナツです",0,"ACCEPTED"),
                (b,"名前はソラです",1,"ACCEPTED"),
                (a,"私の名前、覚えてる？",2,None),
                (a,"名前はナナに訂正します",2,"ACCEPTED"),
                (a,"訂正した名前は？",3,"REJECTED"),
                (b,"私の方の名前は？",4,None),
            ]
            for i,(actor,text,outputs,claim) in enumerate(messages,1):
                body.submit_comment(actor,text)
                await until(lambda:len(ends(session))==i)
                assert len(model.replies)==i and len(model.selects)==i
                assert len(body.sent)==outputs
                row=ends(session)[-1]["payload"]
                if claim is not None:
                    assert row["dialogue_claim"]==claim
                if i in (1,4):
                    assert row["reason"]=="NO_TALK_REPLY"
            assert [x.text for x in body.sent]==["一緒に話そうね。","ナツだったかな。","ナナだね。","ソラだね。"]
        finally:
            await close(stop,task)

    asyncio.run(scenario())


def test_invalid_envelope_wait_and_disabled_claim_never_write():
    source=talk_request()
    valid={"attribute":"名前","value":"ナツ","quote":"名前はナツです"}
    doc=packet("OPEN",(),"こんにちは。",claim=True)
    doc["claim"]=valid
    # No viewer/disclosure claim permission for this fixture binding.
    assert parse_reply(source,json.dumps(doc)) is None
    for malformed in (
        dict(next="WAIT",claim=valid),
        dict(next="RECALL",claim=valid),
        dict(next="END",say={"ground":["OPEN"],"speech":"hello"},claim=valid,understanding_delta=[]),
    ):
        assert parse_reply(source,json.dumps(malformed)) is None
    assert parse_reply(source,'{"next":"WAIT"}').dialogue_claim_status=="NONE"


def test_talk_projection_preserves_exact_historical_observation_and_subject_order():
    row=replace(observed(),temporal_scope="HISTORICAL",
                observed_level="minecraft:overworld",observed_at="2026-12-25T00:00:00+00:00")
    source=talk_request(observations=(row,))
    payload=reply_payload(source,model="fixture",max_tokens=256)
    projected=json.loads(payload["messages"][1]["content"])
    assert projected["shared_experience"]==[row.view()]
    keys=list(projected["shared_experience"][0])
    assert keys[:4]==["ref","subject","skill","outcome"]
    assert keys.index("changes")<keys.index("epistemic_status")
    assert projected["current"]=={"audience":"SHARED","interface_ready":1}
    assert "no physical body meters are supplied" in payload["messages"][0]["content"]
