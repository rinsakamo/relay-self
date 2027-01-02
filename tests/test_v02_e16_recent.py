"""E16: interpreted same-source recent, exact current/quote, independent outcomes."""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace

from relay_v02.chat import (
    Speech,
    SpeechBinding,
    correlated_dialogue_quote,
    recent_dialogue,
)
from relay_v02.control import inspect
from relay_v02.llama_think import reply_payload
from relay_v02.plugins import ChatReceipt
from relay_v02.state import Continuity
from relay_v02.storage import restore
from relay_v02.talk_studio import TalkStudioWorld
from relay_v02.think import parse_reply
from test_v02_a2 import until
from test_v02_e0_broadcast import close, ends, running
from test_v02_e9_automatic_talk import TalkProxy, make_world, uid
from test_v02_e9_conversation_repair import talk_request


def enabled(prior=()):
    base = talk_request(prior=prior)
    return replace(base, dialogue_read_enabled=True, dialogue_claim_enabled=not prior)


def envelope(
    source,
    *,
    speech="今日はよろしくね。",
    heard=None,
    replied=None,
    kind="OPEN",
    claim=None,
    **kwargs,
):
    doc = dict(next="END", say=dict(ground=[] if kind=="PAST_SELF" else [kind], speech=speech))
    if source.chat_expressions:
        doc["say"]["expression"] = None
    if source.dialogue_claim_enabled:
        doc["claim"] = claim
    doc["recent"] = {"heard": heard, "replied": replied}
    doc.update(kwargs)
    return doc


def parse(source, doc):
    return parse_reply(source, json.dumps(doc, ensure_ascii=False))


def test_optional_recent_is_not_a_second_cognition_and_keeps_speech_claim_independent():
    source = enabled()
    schema = reply_payload(source, model="fixture", max_tokens=256)["response_format"]["schema"]
    segment = schema["anyOf"][0]
    assert "recent" not in segment["required"] and "recent" in segment["properties"]
    note = segment["properties"]["recent"]["anyOf"][1]
    assert set(note["required"]) == {"heard", "replied"}
    assert all(x["anyOf"][1]["maxLength"] == 48 for x in note["properties"].values())
    recent = envelope(source, heard="視聴者が過去の食事について質問", replied="再会の挨拶をした")
    actual = parse(source, recent)
    assert (
        actual.text == recent["say"]["speech"] and actual.recent_heard == recent["recent"]["heard"]
    )
    assert actual.recent_replied == recent["recent"]["replied"]
    # Omitting a nonessential field, invalid text or malformed note does not
    # poison a valid utterance or an independently accepted exact claim.
    for bad in (
        [],
        {"heard": "x" * 49, "replied": None},
        {"heard": source.binding.speech.text, "replied": recent["say"]["speech"]},
        {"heard": source.ref.session_id, "replied": "exp:1"},
        {"heard": "内容を聞いた", "replied": "返答した", "speaker": "forged"},
    ):
        doc = dict(recent, recent=bad)
        actual = parse(source, doc)
        assert (
            actual
            and actual.text == recent["say"]["speech"]
            and not actual.recent_heard
            and not actual.recent_replied
        )
    absent = dict(recent)
    absent.pop("recent")
    assert parse(source, absent).recent_heard is None
    invalid = envelope(
        source, kind="PAST_SELF", heard="話し手が経験について質問", replied="自己経験を述べた"
    )
    result = parse(source, invalid)
    assert result and result.shared_utterance is None and result.text == ""
    assert result.recent_heard == "話し手が経験について質問" and result.recent_replied is None
    assert parse(source, {"next": "WAIT"}).talk_next == "WAIT"
    assert parse(source, {"next": "WAIT", "recent": {"heard": None, "replied": None}}) is None
    assert parse(talk_request(), recent) is None
    later = enabled(("第一段落。",))
    result = parse(later, envelope(later, heard="もう一度聞いたことにする", replied="会話を続けた"))
    assert result and result.recent_heard is None and result.recent_replied == "会話を続けた"
    assert reply_payload(later, model="fixture", max_tokens=256)["response_format"]["schema"][
        "anyOf"
    ][0]["properties"]["recent"]["anyOf"][1]["properties"]["heard"] == {"type": "null"}


def test_exact_response_quote_only_and_forbidden_cross_source():
    c = Continuity()
    session, episode, request = uid(), uid(), uid()
    c.session_started(session)
    c.record(
        session,
        "SPEECH_CONTACT_OBSERVED",
        "Perception",
        dict(
            target="viewer",
            route="scope",
            speech_sequence=1,
            frame_sequence=1,
            response_to=None,
            text="元の視聴者原文。",
        ),
    )
    c.record(
        session,
        "SPEECH_SENT",
        "Execution",
        dict(
            target="viewer",
            route="scope",
            speech_sequence=1,
            text="元のリルム原文。",
            request_id=request,
            talk_episode=episode,
            segment_index=1,
            audience_kind="INDIVIDUAL",
            audience_members=["viewer"],
        ),
    )
    binding = SpeechBinding(
        session, Speech(2, "どういう意味？", "viewer", "scope", response_to=request)
    )
    value = correlated_dialogue_quote(binding, c.history)
    assert value and value.text == "元のリルム原文。" and value.matches(binding)
    assert value.view()["authority"] == "WORDS_SAID_ONLY" and request not in json.dumps(
        value.view()
    )
    assert not correlated_dialogue_quote(
        SpeechBinding(session, Speech(2, "同じ質問？", "other", "scope", response_to=request)),
        c.history,
    )
    assert not correlated_dialogue_quote(
        SpeechBinding(session, Speech(2, "同じ質問？", "viewer", "other", response_to=request)),
        c.history,
    )
    assert not correlated_dialogue_quote(SpeechBinding(uid(), binding.speech), c.history)
    assert (
        correlated_dialogue_quote(
            replace(binding, speech=replace(binding.speech, response_to=None)), c.history
        )
        is None
    )
    (projected,) = recent_dialogue(binding, c.history)
    assert projected.viewer_text == "元の視聴者原文。" and projected.self_text == "元のリルム原文。"
    view = json.dumps(projected.recent_view(), ensure_ascii=False)
    assert projected.viewer_text not in view and projected.self_text not in view
    assert projected.recent_view()["reply"]["delivered"]
    assert correlated_dialogue_quote(binding, c.history + [deepcopy(c.history[-1])]) is None


def test_real_runtime_recent_role_correction_ambiguity_failed_delivery_and_references(tmp_path):
    class Body(TalkStudioWorld):
        async def send_talk_segment(self, binding, text, ref, **kwargs):
            if binding.speech.text == "機械の配信が失敗する記録":
                return ChatReceipt(ref, binding, "UNKNOWN")
            return await super().send_talk_segment(binding, text, ref, **kwargs)

    class Model(TalkProxy):
        async def reply(self, request):
            self.replies.append(request)
            doc = json.loads(request.prompt)
            raw = request.binding.speech.text
            assert doc["speech"] == {
                "source": "PERCEPTION",
                "role": "CURRENT_VIEWER",
                "addressed_to": "SELF",
                "quote": raw,
                "epistemic_status": "HEARD",
            }
            assert request.prompt.count(raw) == 1
            assert doc["current"] == {"audience": "SHARED", "interface_ready": 1}
            assert all(
                v["speaker"] == "CURRENT_VIEWER"
                and v["world_scope"] == "SHARED_INTERFACE"
                and v["reply"]["speaker"] == "SELF"
                for v in doc.get("recent_dialogue", ())
            )
            assert all(
                "quote" not in v
                and v["subject"] == "CURRENT_VIEWER"
                and v["source"] == "VIEWER_SELF_REPORT"
                for v in doc.get("viewer_facts", ())
            )
            assert "PRIVATE" not in request.prompt
            claim = None
            heard = "現在の会話の話題を受け取った"
            replied = "話題に応じた返答"
            words = "そうなんだね。"
            kind = "OPEN"
            if raw == "わたしの名前はナツだよ。":
                claim = {"attribute": "名前", "value": "ナツ", "quote": "わたしの名前はナツだよ。"}
                heard = "話者本人が名前を申告"
                replied = "視聴者に挨拶"
                words = "ナツさん、よろしく。"
            elif raw == "わたしの名前はソラだよ。":
                assert not request.viewer_facts and not request.recent_dialogue
                claim = {"attribute": "名前", "value": "ソラ", "quote": raw}
                words = "ソラさん、よろしく。"
            elif raw == "前はナツと言ったけど、正しくはナナだよ。":
                assert [v.value for v in request.viewer_facts] == ["ナツ"]
                claim = {"attribute": "名前", "value": "ナナ", "quote": "正しくはナナだよ。"}
                heard = "本人が名前を訂正したと申告"
                replied = "訂正を受け取った"
                words = "ナナさんと呼ぶね。"
            elif raw == "友達はタマ。私がタマだったら？":
                assert [v.value for v in request.viewer_facts] == ["ナナ"]
                heard = "友人名の話と仮定の問い"
                words = "もしそうだったら、という話だね。"
            elif raw == "ナナではないと言ったらどうする？":
                heard = "否定を含む仮定の質問"
                words = "仮定として考えるね。"
            elif raw == "海を泳いだ経験を覚えている？":
                assert not request.shared_observations
                heard = "過去の海泳ぎ経験について質問"
                kind = "PAST_SELF"  # deliberately invalid speech: input note must survive
                replied = "海にいたと言った"
                words = "泳いだよ。"
            elif raw == "機械の配信が失敗する記録":
                heard = "実際の送信失敗を試す話"
                replied = "この注記は配信失敗なら残らない"
                words = "送信が成功したみたい。"
            elif raw == "もっと説明して？":
                if request.talk_prior:
                    heard = "後続ではこの意味を採用しない"
                    replied = "説明の補足"
                    words = "次の説明。"
                else:
                    heard = "追加説明の依頼"
                    replied = "説明の開始"
                    words = "最初の説明。"
            elif raw == "さっき何て言ったの？":
                assert doc["dialogue_evidence"]["quote"] == "次の説明。"
                assert doc["dialogue_evidence"]["authority"] == "WORDS_SAID_ONLY"
                continued_row = next(
                    v for v in doc["recent_dialogue"] if v.get("heard_meaning") == "追加説明の依頼"
                )
                assert continued_row["reply"]["meanings"] == [
                    {"segment": 1, "text": "説明の開始"},
                    {"segment": 2, "text": "説明の補足"},
                ]
                assert continued_row["accepted_at"] and continued_row["reply"]["accepted_at"]
                words = "先ほど説明を続けたよ。"
            elif raw == "私の名前は？":
                assert [v.value for v in request.viewer_facts] == ["ナナ"]
                assert len(doc["recent_dialogue"]) == 3
                assert not any(v["value"] in ("タマ", "ナツ", "ソラ") for v in doc["viewer_facts"])
                words = "ナナだったかな？"
            elif raw == "僕の名前は？":
                assert [v.value for v in request.viewer_facts] == ["ソラ"]
                assert "ナナ" not in request.prompt
                words = "ソラだったかな？"
            else:
                raise AssertionError(raw)
            result = envelope(
                request, kind=kind, speech=words, claim=claim, heard=heard, replied=replied
            )
            if raw == "もっと説明して？" and not request.talk_prior:
                result["next"] = "CONTINUE"
            return json.dumps(result, ensure_ascii=False)

    async def scenario():
        root = tmp_path / "self"
        _, body = make_world(root, factory=Body)
        model = Model(segments=2)
        stop, task, session = await running(root, body, model)
        try:
            a, b = body.admit_viewer("同名"), body.admit_viewer("同名")
            messages = [
                (a, "わたしの名前はナツだよ。"),
                (b, "わたしの名前はソラだよ。"),
                (a, "前はナツと言ったけど、正しくはナナだよ。"),
                (a, "友達はタマ。私がタマだったら？"),
                (a, "ナナではないと言ったらどうする？"),
                (a, "海を泳いだ経験を覚えている？"),
                (a, "機械の配信が失敗する記録"),
                (a, "もっと説明して？"),
            ]
            for i, (actor, raw) in enumerate(messages, 1):
                body.submit_comment(actor, raw)
                await until(lambda: len(ends(session)) == i)
            sent = body.sent[-1]
            body.submit_comment(a, "さっき何て言ったの？", response_to=sent.ref.request_id)
            await until(lambda: len(ends(session)) == 9)
            body.submit_comment(a, "私の名前は？")
            await until(lambda: len(ends(session)) == 10)
            body.submit_comment(b, "僕の名前は？")
            await until(lambda: len(ends(session)) == 11)
            details = [x["payload"] for x in ends(session)]
            assert [detail.get("dialogue_claim") for detail in details[:3]] == ["ACCEPTED"] * 3
            rejected = details[5]["dialogue_recent"]
            assert (
                details[5]["reason"] == "NO_TALK_REPLY"
                and rejected["heard"] == "過去の海泳ぎ経験について質問"
            )
            assert rejected["replies"] == []
            failed = details[6]["dialogue_recent"]
            assert failed["heard"] == "実際の送信失敗を試す話" and failed["replies"] == []
            continued = details[7]["dialogue_recent"]
            assert continued["heard"] == "追加説明の依頼"
            assert [r["note"] for r in continued["replies"]] == ["説明の開始", "説明の補足"]
            assert len(model.replies) == 12 and len(model.selects) == 11
            # Exact declined input is recent, its false speech and rejected
            # reply meaning are not. Original sent words remain in Continuity.
            probe = model.replies[7]
            view = json.loads(probe.prompt)
            rows = view["recent_dialogue"]
            assert any(
                not row["reply"]["delivered"]
                and row.get("heard_meaning") == "過去の海泳ぎ経験について質問"
                for row in rows
            )
            assert "泳いだよ。" not in probe.prompt
            assert "この注記は配信失敗なら残らない" not in probe.prompt
            sent_events = [
                e for e in session.individual.continuity.history if e["event_type"] == "SPEECH_SENT"
            ]
            assert any(e["payload"]["text"] == "ナツさん、よろしく。" for e in sent_events)
            assert not any(e["payload"]["text"] == "泳いだよ。" for e in sent_events)
            routine = json.dumps(inspect(session, "timeline", {}), ensure_ascii=False)
            assert '"dialogue_recent"' not in routine and "説明の補足" not in routine
            # No TALK interpretation is a shareable physical event.
            from relay_v02.disclosure import SharedContext

            grants = tuple((e["session_id"], e["event_id"]) for e in ends(session))
            grant = SharedContext(
                session.individual.self_id,
                session.individual.soul.version,
                grants,
                experience_context=True,
            )
            assert not session.memory.recall_shared_candidates(grant, session_id=uid())
        finally:
            await close(stop, task)
        assert restore(root).self_id == session.individual.self_id

    asyncio.run(scenario())


def test_exact_terminal_source_and_delivered_request_rejects_forged_or_duplicate_notes():
    c = Continuity()
    sid, episode, request = uid(), uid(), uid()
    c.session_started(sid)
    original = "さっきの内容を教えてもらえる？"
    c.record(
        sid,
        "SPEECH_CONTACT_OBSERVED",
        "Perception",
        dict(
            target="actor",
            route="scope",
            speech_sequence=1,
            frame_sequence=1,
            response_to=None,
            text=original,
        ),
    )
    input_event = c.history[-1]
    sent = "前の内容を説明したよ。"
    c.record(
        sid,
        "SPEECH_SENT",
        "Execution",
        dict(
            target="actor",
            route="scope",
            speech_sequence=1,
            text=sent,
            request_id=request,
            talk_episode=episode,
            segment_index=1,
            audience_kind="INDIVIDUAL",
            audience_members=["actor"],
        ),
    )
    from relay_v02.talk import Topic, surface_words

    row = dict(
        input_event_id=input_event["event_id"],
        speaker="actor",
        route="scope",
        speech_sequence=1,
        topic=Topic.observed(surface_words(original)).view(),
        audience=["actor"],
        body_epoch=2,
        heard="以前の内容の説明を要求した",
        replies=[{"request_id": request, "note": "以前の内容を説明"}],
    )
    c.record(
        sid,
        "RUN_ENDED",
        "Execution",
        dict(skill_id="TALK", speech_event=1, run_id=episode, dialogue_recent=row),
    )
    binding = SpeechBinding(sid, Speech(2, "続けて", "actor", "scope"))
    (group,) = recent_dialogue(binding, c.history)
    assert group.heard_note == row["heard"] and group.replied_notes == ((1, "以前の内容を説明"),)
    assert group.recent_view()["meaning_status"] == "UNVERIFIED_INTERPRETATION"
    history = deepcopy(c.history)
    history[-1]["payload"]["dialogue_recent"]["replies"][0]["request_id"] = uid()
    (group,) = recent_dialogue(binding, history)
    assert not group.replied_notes and group.heard_note == row["heard"]
    history = deepcopy(c.history)
    history[-1]["payload"]["dialogue_recent"]["input_event_id"] = uid()
    (group,) = recent_dialogue(binding, history)
    assert group.heard_note is None and not group.replied_notes
    (group,) = recent_dialogue(binding, c.history + [deepcopy(c.history[-1])])
    assert group.heard_note is None and not group.replied_notes
