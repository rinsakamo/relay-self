"""Actual Studio/TALK -> controlled REST DREAM -> same Self/Audience replay.

The Body and LLM outputs are synthetic fixtures. All Memory, candidate,
Context, parser, scope, Runtime, and delivery paths are product code.
"""
import asyncio
import json
import shutil

from relay_v02.calibration import viewer_claim_calibration_input
from relay_v02.dialogue_memory import has_reported_sentence, reported_sentence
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
                   say=dict(kind="OPEN", refs=[], speech="こんにちは。"))
    assert parse_reply(claim, json.dumps(partial, ensure_ascii=False)).dialogue_claim_status == "PROPOSED"
    malformed = dict(next="END", claim=dict(attribute="名前", value="ミナさん", quote=claim.binding.speech.text),
                     say=dict(kind="OPEN", refs=[], speech="こんにちは。"))
    parsed = parse_reply(claim, json.dumps(malformed, ensure_ascii=False))
    assert parsed.dialogue_claim_status == "REJECTED" and parsed.text == "こんにちは。"

    source = viewer_claim_calibration_input(recall=True)
    wire = reply_payload(source, model="fixture", max_tokens=256)
    answer = {"next": "END", "claim": None,
              "say": {"kind": "VIEWER_RECALL", "refs": ["viewer:1"], "speech": "ミナさんだね。"}}
    result = parse_reply(source, json.dumps(answer, ensure_ascii=False))
    assert result.text == answer["say"]["speech"]
    assert result.shared_utterance.viewer_refs == ("viewer:1",)
    assert result.shared_utterance.observation_refs == ()
    assert result.shared_utterance.basis == "HEARD"
    assert json.loads(source.prompt)["viewer_facts"][0]["ref"] == "viewer:1"
    assert "I, my" in wire["messages"][0]["content"]
    for invalid in (
            dict(kind="VIEWER_RECALL", refs=["viewer:2"], speech="ミナさんだね。"),
            dict(kind="VIEWER_RECALL", refs=["viewer:1"], speech="名前、覚えているよ。"),
            dict(kind="VIEWER_RECALL", refs=["exp:1"], speech="ミナさんだね。"),
            dict(kind="PAST_SELF", refs=["viewer:1"], speech="ミナさんだね。"),
            dict(kind="VIEWER_RECALL", refs=["viewer:1"], speech="ミナさん、viewer:1"),
    ):
        assert parse_reply(source, json.dumps(dict(answer, say=invalid), ensure_ascii=False)) is None
    # Ordinary talk is not mechanically misclassified by the presence of
    # viewer facts; only explicit claimed recall has the value requirement.
    ordinary = dict(kind="OPEN", refs=[], speech="こんにちは。")
    assert parse_reply(source, json.dumps(dict(answer, say=ordinary))).text == "こんにちは。"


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
        answer = dict(kind="OPEN", refs=[], speech="教えてくれてありがとう。", expression=None)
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
                    answer = dict(kind="VIEWER_RECALL", refs=[wanted["ref"]],
                                  speech=wanted["value"]+"、だね。", expression=None)
                    self.used.append((request.binding.speech.speaker, attr, wanted["value"]))
                else:
                    answer = dict(kind="UNKNOWN_VIEWER", refs=[], speech="思い出せないな。", expression=None)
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
            for req in backend.replies:
                if req.binding.speech.speaker == backend.used[0][0]:
                    assert all(f.value not in ("ミオ", "星空を見る") for f in req.viewer_facts)
                else:
                    assert all(f.value not in ("ユイ", "工作") for f in req.viewer_facts)
        finally:
            await close(stop, task)
        assert restore(root).self_id == sid

    asyncio.run(scenario())
