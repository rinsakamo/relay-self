"""Actual Studio/TALK -> controlled REST DREAM -> same Self/Audience replay.

The Body and LLM outputs are synthetic fixtures. All Memory, candidate,
Context, parser, scope, Runtime, and delivery paths are product code.
"""
import asyncio
import json
import shutil
from dataclasses import replace

import pytest

from relay_v02.calibration import viewer_claim_calibration_input
from relay_v02.dialogue_memory import has_reported_sentence, reported_sentence, viewer_fact_views
from relay_v02.llama_think import reply_payload
from relay_v02.memory import memory
from relay_v02.perception import State
from relay_v02.plugins import Receipt, SurvivalWorld
from relay_v02.storage import restore
from relay_v02.think import parse_reply
from test_v02_a2 import until
from test_v02_b4_chat import events
from test_v02_b4_chat import running as run_physical
from test_v02_c2_dream import DreamBackend
from test_v02_e9_automatic_talk import TalkProxy, close, ends, make_world, running


def test_source_span_and_viewer_evidence_contract():
    # No language dictionary or model-inferred identity. A question can
    # contain a name without being an accepted self-report.
    assert has_reported_sentence("海は好きだったかな？ わたしの趣味は陶芸。")
    assert not has_reported_sentence("名前？")
    assert reported_sentence("海は好きだったかな？ わたしの趣味は陶芸。", "趣味は陶芸")
    assert not reported_sentence("海は好きだったかな？ わたしの趣味は陶芸。", "海は好き")
    assert not reported_sentence("海は好きだったかな？ わたしの趣味は陶芸。", "かな？ わたしの趣味")
    assert has_reported_sentence("長い報告です、"*30+"趣味は陶芸。")
    claim = viewer_claim_calibration_input()
    schema = reply_payload(claim, model="fixture", max_tokens=256)["response_format"]["schema"]
    quote = schema["anyOf"][0]["properties"]["claim"]["anyOf"][1]["properties"]["quote"]
    assert quote["type"] == "string" and quote["maxLength"] == 64
    # Partial exact quotes are legitimate, including in long sentences. The
    # actual TALK parser still rejects fabricated content before persistence.
    partial = dict(next="END", claim=dict(attribute="名前", value="ミナ", quote="名前はミナ"),
                   say=dict(ground=["OPEN"], speech="こんにちは。"))
    assert parse_reply(claim, json.dumps(partial, ensure_ascii=False)).dialogue_claim_status == "PROPOSED"
    malformed = dict(next="END", claim=dict(attribute="名前", value="ミナさん", quote=claim.binding.speech.text),
                     say=dict(ground=["OPEN"], speech="こんにちは。"))
    parsed = parse_reply(claim, json.dumps(malformed, ensure_ascii=False))
    assert parsed.dialogue_claim_status == "REJECTED" and parsed.text == "こんにちは。"

    source = viewer_claim_calibration_input(recall=True)
    wire = reply_payload(source, model="fixture", max_tokens=256)
    answer = {"next": "END", "claim": None,
              "say": {"ground":["viewer:1"], "speech": "ミナさんだね。"}}
    result = parse_reply(source, json.dumps(answer, ensure_ascii=False))
    assert result.text == answer["say"]["speech"]
    assert result.shared_utterance.viewer_refs == ("viewer:1",)
    assert result.shared_utterance.observation_refs == ()
    assert result.shared_utterance.basis == "HEARD"
    assert json.loads(source.prompt)["viewer_facts"][0]["ref"] == "viewer:1"
    assert "I, my" in wire["messages"][0]["content"]
    for invalid in (
            dict(ground=["viewer:2"], speech="ミナさんだね。"),
            dict(ground=["viewer:1"], speech="名前、覚えているよ。"),
            dict(ground=["exp:1"], speech="ミナさんだね。"),
            dict(ground=["viewer:1","UNKNOWN_PAST"], speech="ミナさんだね。"),
            dict(ground=["viewer:1"], speech="ミナさん、viewer:1"),
    ):
        assert parse_reply(source, json.dumps(dict(answer, say=invalid), ensure_ascii=False)) is None
    # Ordinary talk is not mechanically misclassified by the presence of
    # viewer facts; only explicit claimed recall has the value requirement.
    ordinary = dict(ground=["OPEN"], speech="こんにちは。")
    assert parse_reply(source, json.dumps(dict(answer, say=ordinary))).text == "こんにちは。"


def test_single_ground_choice_binds_two_reports_and_rejects_unqualified_inference():
    source = viewer_claim_calibration_input(recall=True)
    name, = source.viewer_facts
    hobby = replace(name, attribute="趣味", value="陶芸", quote="趣味は陶芸です。", corrected=False)
    facts = (name, hobby)
    prompt = json.loads(source.prompt)
    prompt["viewer_facts"] = viewer_fact_views(facts)
    source = replace(source, viewer_facts=facts, prompt=json.dumps(prompt, ensure_ascii=False))
    schema = reply_payload(source, model="fixture", max_tokens=256)["response_format"]["schema"]
    say = schema["anyOf"][0]["properties"]["say"]
    assert set(say["required"]) == {"ground", "speech"}
    choices = say["properties"]["ground"]["enum"]
    assert choices == [["viewer:1"], ["viewer:2"], ["viewer:1","viewer:2"],
                       ["viewer:2","viewer:1"], ["UNKNOWN_VIEWER"], ["UNKNOWN_PAST"], ["OPEN"]]

    def answer(ground, speech):
        return parse_reply(source, json.dumps(dict(next="END", claim=None,
                                                   say=dict(ground=ground, speech=speech)), ensure_ascii=False))

    # The exact same natural reply can have different epistemic checks.
    # OPEN is never upgraded from matching the name text, and v28 raw
    # packets do not silently acquire the new protocol's evidence.
    text = "はい、ミナさんですね。覚えていますよ。"
    assert answer(["OPEN"], text).shared_utterance.viewer_refs == ()
    recorded = answer(["viewer:1"], text)
    assert recorded.text == text and recorded.shared_utterance.viewer_refs == ("viewer:1",)
    assert parse_reply(source, json.dumps(dict(next="END", claim=None,
              say=dict(kind="OPEN", refs=[], speech=text)), ensure_ascii=False)) is None

    # Multiple references are allowed if all the disclosed values are
    # actually delivered. Neither source can be repeated or mixed with a
    # no-evidence option or foreign namespace.
    paired = answer(["viewer:2", "viewer:1"], "ミナさんは陶芸が趣味だったね。")
    assert paired and paired.shared_utterance.viewer_reports == (hobby, name)
    audit = paired.shared_utterance.audit_view()
    assert audit["viewer_refs"] == ["viewer:2", "viewer:1"]
    assert [row["value"] for row in audit["viewer_reports"]] == ["陶芸", "ミナ"]
    assert all(row["subject"] == "CURRENT_VIEWER" and row["epistemic_status"] == "HEARD"
               and row["interpretation"] == "UNVERIFIED" and "quote" not in row
               and "speaker" not in row and "route" not in row for row in audit["viewer_reports"])
    assert not audit["model_speech_verified"]
    invalid = (["viewer:1","viewer:1"], ["viewer:1","exp:1"], ["OPEN","viewer:1"],
               ["viewer:3"], ["PAST_SELF"], [], "viewer:1", [False], [None])
    assert all(answer(ground, "ミナさんは陶芸が趣味だったね。") is None for ground in invalid)
    assert answer(["viewer:2", "viewer:1"], "ミナさんですね。") is None
    assert answer(["viewer:1"], ("わからないな。" + "あ"*120 + "ミナ")[:128]) is None
    assert answer(["UNKNOWN_VIEWER"], "もう一回教えてくれる？").reply_epistemic == "UNKNOWN"
    assert answer(["OPEN"], "こんにちは。").text == "こんにちは。"
    # Scope is not an L2 choice; even a forged request projection cannot
    # bind another actor's same-named report or another route.
    for foreign in (replace(name, speaker="another"), replace(name, route="another")):
        data = dict(prompt, viewer_facts=viewer_fact_views((foreign, hobby)))
        with pytest.raises(ValueError):
            replace(source, viewer_facts=(foreign, hobby), prompt=json.dumps(data, ensure_ascii=False))


def test_viewer_ground_does_not_cross_individual_audience():
    from relay_v02.talk import Audience

    source = viewer_claim_calibration_input(recall=True)
    # Existing SpeechBinding is the owner of this gate. A different audience
    # is rejected before Context or L2 could see the private report.
    for audience in (Audience("GROUP", ("viewer", "other")),
                     Audience("INDIVIDUAL", ("other",)), Audience("ALL")):
        target = replace(source.binding.talk, audience=audience)
        with pytest.raises(ValueError):
            replace(source.binding, talk=target)


class ControlledRest(SurvivalWorld):
    """Observed test posture, not fabricated physical experience."""
    def __init__(self):
        super().__init__(hunger=20, health=12, bread=0, stationary=1, threat=0)
        self.resting = 1
        self.handlers = {"REST": self.rest}

    def states(self):
        return (*super().states(), State("Resting", self.resting))

    async def operate(self, operation, target, ref):
        return Receipt(ref, None, "BUSY")


class ReviewFixture(DreamBackend):
    def __init__(self):
        super().__init__(choose_rest=False, result="unchanged")
        self.reviewed_words = []
        self.star_attempts = 0

    def _http(self, path, payload=None):
        if path == "/v1/chat/completions" and "grammar" not in payload:
            prompt = json.loads(payload["messages"][1]["content"])
            if "dialogue" in prompt:
                row = prompt["dialogue"]["dialogue:1"]
                text = row["words"]
                self.reviewed_words.append(text)
                claim, cues = None, []
                if "existing_report" in row:
                    cues = ["自己紹介"]
                elif "ユイ" in text:
                    assert row.get("prior_attribute_keys") == ["名前"]
                    claim = dict(attribute="名前", value="ユイ", quote="わたしの名前はユイだよ。")
                    cues = ["訂正後の呼び名"]
                elif "星空" in text:
                    self.star_attempts += 1
                    # Same malformed result as the previous real model
                    # failure condition: value is not an original substring.
                    value = "星空を見ること" if self.star_attempts == 1 else "星空を見る"
                    claim = dict(attribute="趣味", value=value, quote="星空を見るのが好き")
                    cues = ["天体観測"]
                elif "工作" in text:
                    claim = dict(attribute="趣味", value="工作", quote=text)
                    cues = ["もの作り"]
                response = dict(result=dict(ref="dialogue:1", claim=claim, cues=cues))
                return {"model": self.model, "choices": [{"finish_reason": "stop", "message":
                         {"role": "assistant", "content": json.dumps(response, ensure_ascii=False)}}],
                         "usage": {"prompt_tokens": 60, "completion_tokens": 50}}
        return super()._http(path, payload)


class StudioFixture(TalkProxy):
    def __init__(self, *, recall=False):
        super().__init__(segments=1)
        self.recall = recall
        self.used = []

    async def reply(self, request):
        self.replies.append(request)
        text = request.binding.speech.text
        claim = None
        answer = dict(ground=["OPEN"], speech="教えてくれてありがとう。", expression=None)
        if not self.recall:
            if text in ("わたしの名前はミオだよ。", "わたしの名前もミオだよ。"):
                claim = dict(attribute="名前", value="ミオ", quote=text)
            # Missing/invalid online claims intentionally recovered by DREAM.
        else:
            facts = json.loads(request.prompt).get("viewer_facts", [])
            if "名前" in text or "好きなこと" in text:
                attr = "名前" if "名前" in text else "趣味"
                wanted = next((f for f in facts if f["attribute"] == attr), None)
                if wanted:
                    answer = dict(ground=[wanted["ref"]],
                                  speech=wanted["value"]+"、だね。", expression=None)
                    self.used.append((request.binding.speech.speaker, attr, wanted["value"]))
                else:
                    answer = dict(ground=["UNKNOWN_VIEWER"], speech="思い出せないな。", expression=None)
        return json.dumps(dict(next="END", claim=claim, say=answer), ensure_ascii=False)


def test_actual_world_switch_rotates_invalid_dream_and_uses_corrected_scoped_memory(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        sid, studio = make_world(root)
        seed = StudioFixture()
        stop, task, s = await running(root, studio, seed)
        a, b = studio.admit_viewer("同じ表示名"), studio.admit_viewer("同じ表示名")
        inputs = [(a, "わたしの名前はミオだよ。"), (b, "わたしの名前もミオだよ。"),
                  (a, "訂正するね。わたしの名前はユイだよ。"),
                  (b, "わたしは星空を見るのが好きだよ。"), (a, "わたしは工作が好きだよ。"),
                  (b, "友達のソラはパンが好きだって聞いたよ。"),
                  (a, "海が好きだったかな？")]
        try:
            for i, (viewer, text) in enumerate(inputs, 1):
                studio.submit_comment(viewer, text)
                await until(lambda: len(ends(s)) == i)
        finally:
            await close(stop, task)
        assert restore(root).self_id == sid
        with memory(root, sid) as db:
            before = db._db.execute("SELECT count(*) FROM records WHERE source='DialogueClaim'").fetchone()[0]
            originals = dict(db._db.execute(
                "SELECT id,payload FROM records WHERE source='Continuity' AND "
                "json_extract(payload,'$.payload.relationship')=1 AND "
                "json_extract(payload,'$.source')='Perception'").fetchall())
        assert before == 2 and len(originals) == len(inputs)
        # Identical pre-DREAM checkpoint, same actual Studio actor registry,
        # exactly the same queries as the treatment. No query contaminates
        # the original Self used for the DREAM arm.
        queries = ((a, "前の名前を覚えている？"), (b, "名前は？"),
                   (a, "好きなことは？"), (b, "好きなことは？"))
        control_root = tmp_path / "before"
        shutil.copytree(root, control_root)
        control = StudioFixture(recall=True)
        stop, task, s = await running(control_root, studio, control)
        try:
            for i, (who, text) in enumerate(queries, 1):
                studio.submit_comment(who, text)
                await until(lambda: len(ends(s)) == i and len(studio.sent) == i)
            assert [row.text for row in studio.sent] == [
                "ミオ、だね。", "ミオ、だね。", "思い出せないな。", "思い出せないな。"]
            assert [e["payload"].get("reply_viewer_ref_count", 0) for e in ends(s)] == [1,1,0,0]
        finally:
            await close(stop, task)
        body, reviewer = ControlledRest(), ReviewFixture()
        stop, task, s = await run_physical(root, reviewer, body)
        try:
            for i in range(8):
                await until(lambda: len([e for e in events(s, "RUN_ENDED") if e["skill_id"] == "DREAM"]) >= i+1)
                if i == 7:
                    break
                body.resting = 0
                await s.perception.wait_through(body.publish())
                body.resting = 1
                await s.perception.wait_through(body.publish())
            results = [e for e in events(s, "RUN_ENDED") if e["skill_id"] == "DREAM"]
            assert len(results) == 8
            assert [r["reason"] for r in results].count("NO_DREAM_RESULT") == 1
            assert reviewer.reviewed_words[3] == inputs[3][1]
            assert reviewer.reviewed_words[4] == inputs[4][1]
            assert reviewer.reviewed_words[-1] == inputs[3][1]
            assert sum(r.get("dream_reviewed_dialogue") is True for r in results) == 7
        finally:
            await close(stop, task)
        with memory(root, sid) as db:
            assert db._db.execute("SELECT count(*) FROM records WHERE source='DialogueClaim'").fetchone()[0] == 5
            assert all(db._db.execute("SELECT payload FROM records WHERE id=?", (ident,)).fetchone()[0] == original
                       for ident, original in originals.items())
            assert db._db.execute("SELECT count(*) FROM dialogue_dream_review").fetchone()[0] == 7
        backend = StudioFixture(recall=True)
        stop, task, s = await running(root, studio, backend)
        try:
            for i, (who, text) in enumerate(queries, 1):
                studio.submit_comment(who, text)
                await until(lambda: len(ends(s)) == i and len(studio.sent) == i)
            assert [value for _, _, value in backend.used] == ["ユイ", "ミオ", "工作", "星空を見る"]
            assert [row.text for row in studio.sent] == ["ユイ、だね。", "ミオ、だね。", "工作、だね。", "星空を見る、だね。"]
            assert [e["payload"]["reply_viewer_ref_count"] for e in ends(s)] == [1,1,1,1]
            audit = s.execution.cognition.latest_think["reply_audit"]
            assert [row["value"] for row in audit["viewer_reports"]] == ["星空を見る"]
            assert "quote" not in audit["viewer_reports"][0]
            assert not audit["model_speech_verified"]
            assert len(control.replies) == len(backend.replies) == len(queries)
            for req in backend.replies:
                if req.binding.speech.speaker == backend.used[0][0]:
                    assert all(f.value not in ("ミオ", "星空を見る") for f in req.viewer_facts)
                else:
                    assert all(f.value not in ("ユイ", "工作") for f in req.viewer_facts)
        finally:
            await close(stop, task)
        assert restore(root).self_id == sid

    asyncio.run(scenario())
