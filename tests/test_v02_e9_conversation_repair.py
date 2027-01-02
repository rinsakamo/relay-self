"""E9 literal speech, evidence-fitting and read-only continuation."""
import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import pytest

from relay_v02.budget import CognitionBudgets, RequestBudget
from relay_v02.chat import Speech, SpeechBinding, current_speech_view
from relay_v02.decision import Candidate, Skill, fit_select_view
from relay_v02.disclosure import SharedContext
from relay_v02.llama_think import reply_payload
from relay_v02.memory import memory
from relay_v02.shared_reply import COMMENT_EXCERPT, comment_stimulus
from relay_v02.storage import create, restore
from relay_v02.talk import Audience, TalkTarget, Topic, talk_view
from relay_v02.talk_studio import TalkStudioWorld
from relay_v02.think import parse_reply
from test_v02_a2 import until
from test_v02_e0_broadcast import PRIVATE, close, ends, first_world, running
from test_v02_e9_automatic_talk import TalkProxy
from test_v02_shared_reply_grounding import bound_reply, observed, wire


def talk_request(*, observations=(), prior=()):
    base = bound_reply(observations)
    speech = base.binding.speech
    target = TalkTarget(Topic.observed(speech.words), Audience("INDIVIDUAL", (speech.speaker,)), speech.route)
    binding = SpeechBinding(base.binding.session_id, speech, target)
    prompt = json.loads(base.prompt)
    remaining = 2 - len(prior)
    prompt["talk"] = talk_view(target, prior, remaining)
    prompt["speech"] = current_speech_view(binding)
    return replace(base, binding=binding, prompt=json.dumps(prompt), talk_prior=prior, talk_remaining=remaining)


def reply_wire(basis="HEARD", *, speech="ナツだったかな？", refs=(), **extra):
    payload = dict(kind="PAST_SELF" if basis == "OBSERVED" else "OPEN",
                   refs=list(refs), speech=speech)
    payload.update(extra)
    return json.dumps(dict(next="END", say=payload), ensure_ascii=False)


@pytest.mark.parametrize("basis,language,text", [
    ("HEARD", "ja", "ナツだね！"),
    ("HEARD", "ja", "ナツだったかな？"),
    ("HEARD", "ja", "前に畑の話をしてくれたね。"),
    ("HEARD", "en", "Was it Natsu?"),
    ("HEARD", "en", "You told me about your garden."),
    ("UNKNOWN", "ja", "あれ、いつ会ったんだっけ？"),
    ("UNKNOWN", "ja", "そこはまだ分からないな。"),
    ("UNKNOWN", "ja", "ちょっと考えさせてね。"),
    ("UNKNOWN", "en", "I am not quite sure."),
    ("UNKNOWN", "en", "Could you remind me?"),
    ("OBSERVED", "ja", "パンを食べたら、満腹度が20になったよ！"),
    ("OBSERVED", "en", "I ate some bread and felt better."),
    ("NONE", "ja", "おはよう！"),
    ("NONE", "en", "I like CASUAL clothes."),
    ("NONE", "en", "That seems too POLITE!"),
    ("INFERRED", "ja", "多分、畑から始めるといいかな。"),
    ("FEELING", "ja", "やってみたいな。"),
])
def test_talk_speech_is_exact_without_grounding_phrase(basis, language, text):
    facts = (observed(),) if basis=="OBSERVED" else ()
    refs = ["exp:1"] if facts else []
    source = talk_request(observations=facts)
    result = parse_reply(source, reply_wire(basis, speech=text, refs=refs))
    expected_basis = "OBSERVED" if basis == "OBSERVED" else "OPEN"
    assert result is not None and result.reply_epistemic == expected_basis
    assert result.text == text  # including confident HEARD, and no required question in UNKNOWN
    assert result.observation_refs == tuple(refs)
    audit = result.shared_utterance.audit_view()
    assert set(audit) == {"purpose", "basis", "refs", "observed_facts", "factual_core", "model_speech",
                          "model_speech_verified", "model_speech_included", "proposed_speech", "talk_kind"}
    assert audit["basis"] == expected_basis and audit["refs"] == refs
    assert audit["factual_core"] == "" and audit["model_speech"] == audit["proposed_speech"] == text
    assert not audit["model_speech_verified"] and audit["model_speech_included"]
    assert audit["observed_facts"] == [row.view() for row in facts]


def test_new_wire_shape_and_fail_closed_provenance():
    source = talk_request(observations=(observed(),))
    schema = reply_payload(source, model="mock", max_tokens=256)
    variants = schema["response_format"]["schema"]["anyOf"][0]["properties"]["say"]["anyOf"]
    for row in variants:
        properties = row["properties"]
        assert set(properties) == set(row["required"]) == {"kind","refs","speech"}
        assert properties["speech"]["minLength"] == 1
        assert properties["speech"]["maxLength"] == 128
    instructions = schema["messages"][0]["content"]
    assert "full original input" in instructions and "WAIT" in instructions
    assert "Only the completed speech itself is spoken" in instructions
    assert "no fixed phrasing" in instructions
    assert "grounding_voice" not in instructions and "host renders" not in instructions
    for raw in (
        reply_wire(grounding_voice="CASUAL"), reply_wire(speech=""),
        reply_wire("UNKNOWN",speech=" "), reply_wire("OBSERVED",refs=["exp:1"],speech=""),
        reply_wire(speech="x"*97), reply_wire(speech=source.ref.session_id),
        reply_wire(speech="talk_next"), reply_wire(speech="exp:1"),
        reply_wire(speech='{"basis":"HEARD"}'), reply_wire(refs=["exp:1"]),
        reply_wire("UNKNOWN",refs=["exp:1"]), reply_wire("OBSERVED",refs=[]),
        reply_wire("OBSERVED",refs=["exp:2"]), reply_wire("OBSERVED",refs=["exp:1","exp:1"]),
        reply_wire(language="unknown"), reply_wire(purpose="ANSWER"), reply_wire(scope="SELF_PAST"),
        reply_wire(kind="UNKNOWN"),
        reply_wire("GENERAL_KNOWLEDGE",speech="パンを作れるよ。",ghost="extra"),
    ):
        assert parse_reply(source, raw) is None
    yes=reply_wire("OBSERVED", refs=["exp:1"], speech="パンを食べたよ。")
    result=parse_reply(source, yes)
    assert result and result.text=="パンを食べたよ。"
    assert result.shared_utterance.audit_view()["observed_facts"] == [observed().view()]
    # The audit never treats an unsupported paraphrase or contradictory free
    # prose as newly observed truth, even when a real observation ref exists.
    conflicting=parse_reply(source, reply_wire("OBSERVED",refs=["exp:1"],speech="パンを食べなかったよ。"))
    assert conflicting and not conflicting.shared_utterance.audit_view()["model_speech_verified"]
    assert conflicting.shared_utterance.audit_view()["observed_facts"] == [observed().view()]
    wait=json.dumps(dict(next="WAIT"))
    assert parse_reply(source, wait).talk_next == "WAIT"
    # Invalid envelopes, unlike an explicit WAIT, cannot speak or write.
    raw=json.loads(yes)
    raw["understanding_delta"]=[{"op":"ADD"}]
    assert parse_reply(source,json.dumps(raw)) is None
    raw=json.loads(yes)
    del raw["next"]
    assert parse_reply(source,json.dumps(raw)) is None
    raw=json.loads(wait)
    raw["result"]={"speech":"実行して"}
    assert parse_reply(source,json.dumps(raw)) is None


def test_e8_legacy_grounded_core_unchanged():
    base=bound_reply((observed(),))
    heard=parse_reply(base,wire(basis="HEARD",speech="ナツだね。"))
    unknown=parse_reply(base,wire(basis="UNKNOWN",speech="もう一度教えて？"))
    known=parse_reply(base,wire(basis="OBSERVED",refs=["exp:1"]))
    assert heard.text == "今の話は聞きました。自分で確かめたわけではありません。 ナツだね。"
    assert unknown.text == "今話せる記録からは、そこまでは分かりません。 もう一度教えて？"
    assert "満腹度は12から20" in known.text
    assert known.shared_utterance.audit_view()["model_speech_included"] is False
    schema=reply_payload(base,model="mock",max_tokens=256)
    assert "host speaks" in schema["messages"][0]["content"]


def test_excerpt_is_literal_bounded_and_not_tiny_when_long_span_crosses():
    for text in ("返事不要、聞いていてね。", "返" + "あ"*180, "あ"*40+"漢字"*40, "a"*200):
        speech = Speech(1, text, "person", "world")
        view = comment_stimulus(speech, whole_spans=True)
        assert 1 <= len(view["text"]) <= COMMENT_EXCERPT
        assert view["text"] == text[:len(view["text"])]
        assert view["truncated"] == (len(text) > len(view["text"]))
        if len(text) > COMMENT_EXCERPT:
            assert len(view["text"]) >= COMMENT_EXCERPT//2
        else:
            assert view["text"] == text


async def world_with_budget(root, backend, limit):
    # 663 chars and the real product Context path, independently authored test Soul.
    soul = "わたしは新しい話を知りたいな。" * 44
    sid = create(root, soul, [PRIVATE])
    grant = SharedContext(sid, restore(root).soul.version, relationship_scope="private-studio:test")
    world = TalkStudioWorld("test", grant)
    stop, task, session = await running(root, world, backend)
    session.execution.cognition.configure_budgets(
        CognitionBudgets(RequestBudget(limit, 1, 6), RequestBudget(limit, 256, 12)))
    return world, stop, task, session


def test_actual_burst_preserves_short_complete_source_and_l2_may_wait_on_longer_original(tmp_path):
    class Evidence(TalkProxy):
        def __init__(self):
            super().__init__(segments=1)
        async def select(self, prompt, identifiers):
            data = json.loads(prompt)
            self.selects.append(data)
            for key, value in data["options"].items():
                if value == "DEFER":
                    continue
                stimulus = value["speech"]
                original_prefix = stimulus["text"]
                # The short source must not be a one-char excerpt.
                assert original_prefix != "返"
                if original_prefix.startswith("返事不要"):
                    assert original_prefix == "返事不要、聞いていてね。" and not stimulus["truncated"]
                    continue
                return key
            return next(k for k, value in data["options"].items() if value == "DEFER")
        async def reply(self, request):
            if request.binding.speech.text.endswith("返事は要らないよ。"):
                self.replies.append(request)
                return json.dumps(dict(next="WAIT"))
            return await super().reply(request)
    async def scenario():
        backend = Evidence()
        body, stop, task, session = await world_with_budget(tmp_path/"self", backend, 3512)
        try:
            people = [body.admit_viewer("同名") for _ in range(8)]
            for i in range(30):
                msg = ("返事不要、聞いていてね。" if i % 3 != 0 else
                       "今日は畑を作りたい。"*10 + "返事は要らないよ。")
                body.submit_comment(people[i%8], msg)
            await until(lambda: len(body.studio_status()["comments"])==30 and all(
                row["status"]=="DECLINED" for row in body.studio_status()["comments"]))
            assert not body.sent
            assert all(r.binding.speech.text.endswith("返事は要らないよ。") for r in backend.replies)
            assert len(backend.replies)==10
            assert any(len(row["options"]) < 5 for row in backend.selects)
            assert all(not (v.get("speech",{}).get("text")=="返") for row in backend.selects
                       for v in row["options"].values() if isinstance(v,dict))
            before = len(ends(session))
            body.submit_comment(people[0], "新しい話をしよう？")
            await until(lambda: len(body.sent)==1 and len(ends(session))>before)
        finally:
            await close(stop, task)
    asyncio.run(scenario())


@pytest.mark.parametrize("limit", [3317, 3512, 4096])
def test_actual_viewer_read_authority_survives_continuation_without_second_write(tmp_path, limit):
    class Names(TalkProxy):
        async def reply(self, request):
            speech=request.binding.speech.text
            data=json.loads(request.prompt)
            self.replies.append(request)
            claim=None
            if speech.startswith("名前は"):
                claim=dict(attribute="名前", value=speech[3:-2], quote=speech)
            elif speech=="続きも教えて？":
                assert [r.value for r in request.viewer_facts]==["ナツ"]
                assert data["viewer_facts"][0]["epistemic_status"]=="HEARD"
                assert request.dialogue_read_enabled and request.dialogue_claim_enabled==(not request.talk_prior)
                assert "ケン" not in request.prompt
                with pytest.raises(ValueError):
                    replace(request, dialogue_read_enabled=False)
                for wrong in (replace(request.viewer_facts[0], speaker="other"),
                              replace(request.viewer_facts[0], route="other")):
                    with pytest.raises(ValueError):
                        replace(request, viewer_facts=(wrong,))
                if request.talk_prior:
                    with pytest.raises(ValueError):
                        replace(request, dialogue_claim_enabled=True)
                    # A proposed write on the second segment is not a valid wire.
                    bad=dict(next="END",say=dict(kind="OPEN",refs=[],speech="継続",expression=None),
                             claim={"attribute":"known","value":"続き","quote":speech})
                    assert parse_reply(request,json.dumps(bad)) is None
            elif request.binding.speech.speaker is None:
                assert not request.dialogue_read_enabled and not request.dialogue_claim_enabled and not request.viewer_facts
            assert PRIVATE not in request.prompt
            result=dict(kind="OPEN",refs=[],
                        speech="続けようね。" if not request.talk_prior else "また話そうね。",expression=None)
            more=speech=="続きも教えて？" and not request.talk_prior
            payload=dict(next="CONTINUE" if more else "END",say=result)
            if request.dialogue_claim_enabled:
                payload["claim"]=claim
            return json.dumps(payload,ensure_ascii=False)
    async def scenario():
        backend=Names(segments=2,kind=None)
        body,stop,task,session=await world_with_budget(tmp_path/"self", backend, limit)
        try:
            a,b=body.admit_viewer("同名"),body.admit_viewer("同名")
            for i,(person,text) in enumerate([(a,"名前はナツです"),(b,"名前はケンです"),(a,"続きも教えて？")],1):
                body.submit_comment(person,text)
                await until(lambda:len(ends(session))==i)
            assert len(body.sent)==4
            assert len([q for q in backend.replies if q.binding.speech.text=="続きも教えて？"])==2
            # GROUP / SELF share output route, but no individual fact-reading authority.
            for kind in ("GROUP","SELF"):
                backend.kind=kind
                before=len(ends(session))
                body.open_floor(audience_handles=(a,b) if kind=="GROUP" else ())
                await until(lambda:len(ends(session))==before+1)
                assert backend.replies[-1].binding.talk.audience.kind==kind
                assert not backend.replies[-1].viewer_facts
        finally:
            await close(stop,task)
    asyncio.run(scenario())


def test_talk_one_candidate_compacts_labels_before_literal_source_and_never_one_char():
    source = talk_request()
    speech = replace(source.binding.speech, text="x"*512, display_name="長い名前"*12)
    target = TalkTarget(Topic.observed(speech.words),
                        Audience("INDIVIDUAL", (speech.speaker,), (speech.display_name,)), speech.route)
    binding = SpeechBinding(source.binding.session_id, speech, target)
    key = target.key(speech.sequence)
    candidate = Candidate(Skill("TALK","CHAT","Speech",key,profile="AUTOMATIC"), key,.5,binding)
    body = dict(current={"audience":"SHARED","interface_ready":1}, goals=[], recent=[],
                active=[], soul="fixture", understanding=[], profile="DECISION")
    full, _ = fit_select_view(body,(candidate,),4096,ranked=(key,))
    size = len(json.dumps(full,ensure_ascii=False,separators=(",",":")))
    assert full["options"]["A"]["speech"]["text"] == "x"*96
    fitted = []
    for limit in range(size-100,size+1):
        view, options = fit_select_view(body,(candidate,),limit,ranked=(key,))
        if view is not None:
            assert options["A"] is candidate
            text = view["options"]["A"]["speech"]["text"]
            assert text in ("x"*96,"x"*48)
            assert view["options"]["A"]["talk"]["audience"]["kind"]=="INDIVIDUAL"
            assert "alias" in view["options"]["A"]["talk"]["audience"]["members"][0]
            fitted.append(len(text))
    assert 48 in fitted and 96 in fitted
    # Ordinary E8 wire does not forbid a tone word in natural prose.
    result = parse_reply(bound_reply(), wire(purpose="SOCIAL",basis="NONE",language="en",speech="I like CASUAL clothes."))
    assert result is not None and result.text=="I like CASUAL clothes."


def test_actual_runtime_natural_recollection_and_unknown_are_sent_verbatim(tmp_path):
    class Natural(TalkProxy):
        def __init__(self):
            super().__init__(segments=1)
            self.spoken=[]
        async def reply(self, request):
            self.replies.append(request)
            text=request.binding.speech.text
            doc=dict(next="END",say=dict(kind="OPEN",refs=[],
                     speech="教えてくれてありがとう！",expression=None))
            if request.dialogue_claim_enabled:
                doc["claim"]=None
            if text=="名前はナツだよ。":
                doc["claim"] = dict(attribute="名前",value="ナツ",quote=text)
            elif text=="名前、覚えてる？":
                assert [row.value for row in request.viewer_facts]==["ナツ"]
                assert json.loads(request.prompt)["viewer_facts"][0]["epistemic_status"]=="HEARD"
                assert "confidence" in json.loads(request.prompt)["viewer_facts"][0]
                doc["say"].update(speech="ナツだったかな？")
            elif text=="昨日会ったっけ？":
                assert not request.shared_observations
                doc["say"].update(speech="あれ、いつ会ったんだっけ？")
            elif text=="覚えている？":
                assert not request.viewer_facts  # another viewer with the same display name
                doc["say"].update(speech="まだ思い出せないな。")
                # Prose and a question cannot become a viewer fact. Invalid current-source write is rejected.
                doc["claim"]=dict(attribute="名前",value="ナツ",quote="ナツだったかな？")
            self.spoken.append(doc["say"]["speech"])
            return json.dumps(doc,ensure_ascii=False)
    async def scenario():
        backend=Natural()
        body,stop,task,session=await world_with_budget(tmp_path/"self",backend,4096)
        try:
            a,b=body.admit_viewer("同名"),body.admit_viewer("同名")
            for index,(actor,text) in enumerate([(a,"名前はナツだよ。"),(a,"名前、覚えてる？"),
                                                (a,"昨日会ったっけ？"),(b,"覚えている？")],1):
                body.submit_comment(actor,text)
                await until(lambda:len(body.sent)==index and len(ends(session))==index)
            assert [out.text for out in body.sent]==backend.spoken
            assert backend.spoken==["教えてくれてありがとう！","ナツだったかな？","あれ、いつ会ったんだっけ？","まだ思い出せないな。"]
            audit=session.execution.cognition.latest_think["reply_audit"]
            assert audit["basis"]=="OPEN" and audit["refs"]==[] and not audit["model_speech_verified"]
            # Invalid write remains rejected, and the public Body output contains no audit fields.
            assert not any("epistemic_status" in out.text or "grounding_voice" in out.text for out in body.sent)
            assert ends(session)[-1]["payload"]["dialogue_claim"] == "REJECTED"
        finally:
            await close(stop,task)
    asyncio.run(scenario())


@pytest.mark.parametrize("disclose", [False, True])
def test_actual_observed_talk_prose_never_updates_physical_evidence(tmp_path, disclose):
    # An intentionally false authored reply is a synthetic adversarial probe:
    # record the actual delivered words as dialogue only; a typed sighting
    # or physical action is still exclusively drawn from its validated source.
    class Probe(TalkProxy):
        async def reply(self, request):
            self.replies.append(request)
            assert PRIVATE not in request.prompt
            assert not request.recall_available
            assert bool(request.shared_observations) == disclose
            result=dict(kind="PAST_SELF" if disclose else "OPEN", refs=["exp:1"] if disclose else [],
                        speech="パンは食べなかったよ。" if disclose else "前のこと、もう一度教えて？",
                        expression=None)
            doc=dict(next="END",say=result,**({"claim":None} if request.dialogue_claim_enabled else {}))
            return json.dumps(doc,ensure_ascii=False)
    async def scenario():
        root=tmp_path/"self"
        sid=create(root,"素直で頑張り屋。", [PRIVATE])
        origin=await first_world(root)  # entirely synthetic Body, not a live game
        snapshot=restore(root)
        key=":".join(origin)
        with memory(root,sid) as db:
            original=db.inspect(key)
            assert original["kind"]=="EXPERIENCE"
        grant=SharedContext(sid,snapshot.soul.version,(origin,) if disclose else (),
                            relationship_scope="private-studio:test")
        body=TalkStudioWorld("test",grant)
        backend=Probe(segments=1)
        stop,task,session=await running(root,body,backend)
        try:
            a=body.admit_viewer("同名")
            body.submit_comment(a,"bread experience")
            await until(lambda:len(body.sent)==1 and len(ends(session))==1)
            output=body.sent[0].text
            assert output==("パンは食べなかったよ。" if disclose else "前のこと、もう一度教えて？")
            audit=session.execution.cognition.latest_think["reply_audit"]
            assert not audit["model_speech_verified"] and not audit["factual_core"]
            if disclose:
                assert len(backend.replies)==1
                assert backend.replies[0].recall_status=="MATCHED" and backend.replies[0].recall_available is False
                assert audit["observed_facts"] and audit["observed_facts"][0]["changes"]["hunger"]=={"before":12,"after":20}
            else:
                assert not audit["observed_facts"]
            assert session.memory.inspect(key)==original
            sent=[e for e in session.individual.continuity.history if e["event_type"]=="SPEECH_SENT"]
            assert len(sent)==1 and sent[0]["payload"]["text"]==output
            ended=ends(session)[0]
            assert ended["payload"]["reply_epistemic"]==("OBSERVED" if disclose else "OPEN")
            assert output not in json.dumps(ended,ensure_ascii=False)
            # Neither speech nor terminal THINK/TALK receipt qualifies as
            # another measured physical experience, even if explicitly named.
            refs=tuple((row["session_id"],row["event_id"]) for row in (sent[0],ended))
            await until(lambda:all(session.memory.inspect(":".join(ref)) is not None for ref in refs))
            next_session=str(uuid4())
            assert session.memory.disclosed_experiences((origin,),session_id=next_session)
            assert not session.memory.disclosed_experiences(refs,session_id=next_session)
            assert session.individual.understanding.export()==snapshot.understanding.export()
        finally:
            await close(stop,task)
    asyncio.run(scenario())
