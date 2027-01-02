"""Ordinary Runtime startup and persistent measurement reuse with fake llama.cpp HTTP."""

import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.cli import config
from relay_v02.llama_backend import BUILD, CONTEXT, LlamaBackend
from relay_v02.llama_profile import llama_profile_preparation
from relay_v02.plugins import MockWorldBody
from relay_v02.runtime import start
from relay_v02.storage import create

RIG = {
    "cpu": "CPU",
    "gpu": "GPU",
    "vram_bytes": 1024,
    "gpu_layers": 49,
    "model_sha256": "a" * 64,
    "quantization": "Q4_K_M",
    "tokenizer_revision": "tok-v1",
    "template_revision": "chat-v1",
    "settings_sha256": "b" * 64,
}


class FakeLlama(LlamaBackend):
    def __init__(self):
        super().__init__("http://127.0.0.1:18194", "fixture")
        self.probes = []
        self.lose_think = False

    def _http(self, path, payload=None):
        if path == "/props":
            return dict(
                build_info=BUILD,
                model_alias=self.model,
                total_slots=1,
                default_generation_settings={"n_ctx": CONTEXT},
            )
        if path == "/v1/models":
            return {"data": [{"id": self.model}]}
        if path == "/slots":
            return [{"n_ctx": CONTEXT, "is_processing": False}]
        if path == "/apply-template":
            return {"prompt": "Q:"}
        if path == "/tokenize":
            return {"tokens": [{"id": ord(c), "piece": c} for c in payload["content"]]}
        assert path == "/v1/chat/completions"
        context = json.loads(payload["messages"][1]["content"])
        self.probes.append(context)
        select = "grammar" in payload
        if not select and self.lose_think:
            raise ConnectionError("test lost completion")
        answer = "A" if select else '{"result":{"reply":"OK"},"understanding_delta":null}'
        if context.get("talk"):
            if context["speech"]["quote"] == "わたしの名前はミナだよ。":
                answer = json.dumps(dict(next="END", claim=dict(attribute="名前", value="ミナ", quote=context["speech"]["quote"]),
                                         say=dict(ground=["OPEN"], speech="ミナさんですね。")), ensure_ascii=False)
            elif "viewer_facts" in context:
                answer = json.dumps(dict(next="END", claim=None, say=dict(ground=["viewer:1"], speech="ミナさんだね。")), ensure_ascii=False)
            else:
                answer = '{"next":"END","say":{"ground":["UNKNOWN_PAST"],"speech":"まだ確認できないな。"}}'
        elif context["profile"] == "DREAM" and "dialogue" in context:
            row = context["dialogue"]["dialogue:1"]
            claim = None if "existing_report" in row else dict(attribute="趣味", value="ボルダリング", quote=row["words"])
            answer = json.dumps({"result": {"ref": "dialogue:1", "claim": claim, "cues": ["岩壁で運動"]}}, ensure_ascii=False)
        elif context["profile"] == "DREAM":
            answer = json.dumps({"result": {"evaluated_ids": [], "evaluated_experience_refs": list(context["experiences"]),
                               "changes": [], "recall_cues": [{"ref": "exp:1", "cues": ["パンを食べた経験"]}]}})
        elif context["profile"] == "THINK_QUESTION":
            answer = '{"result":{"question":"Is the evidence sufficient?","hypotheses":[],"intent":{"kind":"REFLECT"}}}'
        return {
            "model": self.model,
            "choices": [
                {
                    "finish_reason": "length" if select else "stop",
                    "message": {"role": "assistant", "content": answer},
                }
            ],
            "usage": {"completion_tokens": 1 if select else 14, "prompt_tokens": 60},
        }


def test_startup_measures_then_reuses_across_individuals_and_recalibrates(tmp_path):
    roots = [tmp_path / x for x in ("first", "second")]
    for root in roots:
        create(root, "not in calibration", [])
    profile = llama_profile_preparation(tmp_path / "profiles", RIG)
    backend = FakeLlama()
    measured = []

    async def case(root, preparation):
        stop = asyncio.Event()

        def record(session):
            measured.append(session.profile)
            stop.set()

        await start(root, backend, MockWorldBody(), stop, record, profile_preparation=preparation)

    async def all_cases():
        await case(roots[0], profile)
        await case(roots[1], profile)
        assert len(backend.probes) == 20
        await case(roots[1], replace(profile, force=True))
        assert len(backend.probes) == 40
        await case(
            roots[1], llama_profile_preparation(tmp_path / "profiles", {**RIG, "gpu": "other"})
        )
        assert len(backend.probes) == 60

    asyncio.run(all_cases())
    assert measured[0] == measured[1]
    assert measured[0].stable_context_tokens == 74
    assert [s.kind for s in measured[0].samples] == (
        ["SELECT"] * 4 + ["THINK"] * 4 + ["QUESTION"] * 3
        + ["STRUCTURED_QUESTION"] * 2 + ["QUESTION", "SELECT", "QUESTION", "THINK", "THINK", "THINK", "THINK"]
    )
    assert all(s.response_ms > 0 for s in measured[0].samples)
    assert "not in calibration" not in str(backend.probes)
    assert len(list((tmp_path / "profiles").glob("*.json"))) == 2


def test_missing_completion_stops_before_world_and_does_not_publish(tmp_path):
    class NotConnected(MockWorldBody):
        async def connect(self, *_):
            pytest.fail("WorldBody must not be connected after failed calibration")

    async def case():
        root = tmp_path / "self"
        create(root, "fixture", [])
        backend = FakeLlama()
        backend.lose_think = True
        with pytest.raises(ConnectionError):
            await start(
                root,
                backend,
                NotConnected(),
                asyncio.Event(),
                lambda _: pytest.fail("READY"),
                profile_preparation=llama_profile_preparation(tmp_path / "profiles", RIG),
            )
        assert len(backend.probes) == 5
        assert not (tmp_path / "profiles").exists()

    asyncio.run(case())


def test_cli_profile_is_explicit_and_resolves_relative_store_directory(tmp_path):
    c = tmp_path / "relay.toml"
    c.write_text(
        'directory = "self"\nbackend = "llama_cpp"\n'
        '[llama_cpp]\nendpoint = "http://127.0.0.1:18194"\nmodel = "fixture"\n'
        '[llama_cpp.profile]\ndirectory = "profiles"\nforce = true\n'
        "[llama_cpp.profile.rig]\n"
        + "".join(f"{key} = {json.dumps(value)}\n" for key, value in RIG.items())
    )
    prep = config(c, False)[-1]
    assert prep.force and prep.store.directory == tmp_path / "profiles"


def test_predispatch_stop_skips_remaining_calibration_tokenization(monkeypatch):
    from threading import Event

    backend = FakeLlama()
    entered = Event()
    release = Event()
    original = backend._http
    tokenizations = []

    def delayed_http(path, payload=None):
        if path == "/tokenize":
            tokenizations.append(payload["content"])
            if len(tokenizations) == 2:
                entered.set()
                assert release.wait(3)
        return original(path, payload)

    monkeypatch.setattr(backend, "_http", delayed_http)

    async def case():
        await backend.connect()
        prompt = '{"profile":"DECISION","options":{"A":{},"B":{},"C":"DEFER"}}'
        handle = backend.begin_select(prompt, ("A", "B", "C"))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert await handle.stop()
        finally:
            release.set()
        assert await handle.reply == ""
        assert tokenizations == ["Q:", "Q:A"]
        assert backend.probes == []
        await backend.close()

    asyncio.run(case())


@pytest.mark.parametrize(
    "extra", [{"role": "user"}, {"function_call": {"name": "x"}}, {"refusal": "not a selection"}]
)
def test_invalid_select_content_does_not_confuse_content_with_stop(monkeypatch, extra):
    backend = FakeLlama()
    original = backend._http

    def http(path, body=None):
        response = original(path, body)
        if path == "/v1/chat/completions":
            response["choices"][0]["message"].update(extra)
        return response

    async def case():
        monkeypatch.setattr(backend, "_http", http)
        await backend.connect()
        prompt = '{"profile":"DECISION","options":{"A":{},"B":"DEFER"}}'
        invalid = backend.begin_select(prompt, ("A", "B"))
        assert await invalid.reply == "" and invalid.confirmed
        monkeypatch.setattr(backend, "_http", original)
        following = backend.begin_select(prompt, ("A", "B"))
        assert await following.reply == "A" and following.confirmed

    asyncio.run(case())


def test_representative_calibration_uses_real_context_and_the_exact_presented_labels(monkeypatch):
    from relay_v02.calibration import calibration_inputs
    from relay_v02.decision import Context
    from relay_v02.llama_think import reply_payload
    from relay_v02.state import Continuity

    selects, thoughts = [], []
    real_select, real_reply = Context.compile, Context.compile_reply

    def capture_select(self, *args, **kwargs):
        if self.state.continuity.sequence:
            Continuity.restore(self.state.continuity.export())
        result = real_select(self, *args, **kwargs)
        selects.append((result[0], tuple(result[1])))
        return result

    def capture_reply(self, *args, **kwargs):
        result = real_reply(self, *args, **kwargs)
        thoughts.append(result)
        return result

    monkeypatch.setattr(Context, "compile", capture_select)
    monkeypatch.setattr(Context, "compile_reply", capture_reply)
    monkeypatch.setattr("sqlite3.connect", lambda *_a, **_k: pytest.fail("live catalog"))
    s, t = calibration_inputs()
    assert s == tuple(selects) and t == tuple(thoughts)
    assert (s, t) == calibration_inputs()  # no random reference in a measured prompt
    assert [json.loads(prompt)["profile"] for prompt, _ in s] == ["DECISION", "PICK", "DECISION", "DECISION"]
    assert len(s[0][0]) < len(s[1][0]) < len(s[2][0]) <= 4096
    assert 300 < len(t[0].prompt) < len(t[1].prompt) <= 3072
    assert 2700 <= len(t[2].prompt) < 3000
    assert 3800 <= len(t[3].prompt) <= 4096
    assert len({r.ref.request_id for r in t}) == len(t)
    for request in t[2:]:
        context = json.loads(request.prompt)
        assert "experience" not in context
        notes = context["understanding"]
        assert all(row["epistemic_status"] == "REMEMBERED" for row in notes)
        assert any("空腹が和らいだ" in row["text"] for row in notes)
        assert any("no change in my supply" in row["text"] for row in notes)
    for prompt, labels in s:
        case = json.loads(prompt)
        assert tuple(case["options"]) == labels
        assert case["options"][labels[-1]] == "DEFER"
        assert case["goals"] and case["current"]["bread"] > 0
    assert {
        choice["skill"]["target"] for choice in list(json.loads(s[1][0])["options"].values())[:-1]
    } == {"bread", "apple"}
    prior = json.loads(s[2][0])["recent"][0]["payload"]
    assert prior["outcome"] == "SUCCESS" and prior["before"]["hunger"] < prior["after"]["hunger"]
    assert [len(r.presented_ids) for r in t] == [2, 6, 14, 20]
    for request in t:
        body = reply_payload(request, model="fixture", max_tokens=256)
        prompt = json.loads(body["messages"][1]["content"])
        assert prompt["speech"] == request.binding.speech.text
        assert prompt["current"]["health"] > 0
        assert request.presented_ids == {e["id"] for e in prompt["understanding"]}
        assert all(key in json.dumps(body["response_format"]) for key in request.presented_ids)


@pytest.mark.parametrize("revision", [1, 2, 3, 4, 6, 11, 13, 14, "15-external", "15-structured", 16, 17, 18, 21, 22, 28])
def test_old_probe_reports_stay_intact_but_never_activate_b_only(tmp_path, revision):
    from hashlib import sha256

    from relay_v02.llama_backend import THINK_DEV_TOKENS
    from relay_v02.profile import Measurements, Sample

    async def case():
        profile = llama_profile_preparation(tmp_path, RIG)
        backend = FakeLlama()
        await backend.connect()
        current = await profile.identify(backend)
        old_tag = {4: "llama-profile-b-only-v4", 6: "llama-profile-b-only-v6-question-relevance",
                   11: "llama-profile-v11-learned-location", 13: "llama-profile-v13-purpose-progress",
                   14: "llama-profile-v14-will", "15-external": "llama-profile-v15-external-knowledge",
                   "15-structured": "llama-profile-v15-structured-question",
                   16: "llama-profile-v16-structured-question-external-knowledge",
                   17: "llama-profile-v17-structured-question-knowledge-purpose",
                   18: "llama-profile-v18-move-intent-direction-uncertainty",
                   21: "llama-profile-v21-brace-crisis", 22: "llama-profile-v22-grounded-talk",
                   28: "llama-profile-v28-viewer-spans-20-required"}.get(
            revision, f"llama-profile-v{revision}"
        )
        structured = "512:20:" if revision in ("15-structured", 16, 17, 18, 21, 22, 28) else ""
        old_key = f"{old_tag}:{THINK_DEV_TOKENS}:{structured}{RIG['settings_sha256']}"
        old = replace(current, settings_sha256=sha256(old_key.encode()).hexdigest())
        stale = Measurements(
            100,
            ("A", "Z"),
            (Sample("SELECT", 20, 9, 1), Sample("THINK", 12, 8, 1)),
        )
        profile.store.save(old, stale)
        previous_bytes = profile.store.path(old).read_bytes()
        result = await profile.prepare(backend)
        assert len(backend.probes) == 20 and await profile.prepare(backend) == result
        assert len(backend.probes) == 20 and result.select_identifiers == ("A", "B", "C", "D", "E")
        assert profile.store.load(old) == stale
        assert profile.store.path(old).read_bytes() == previous_bytes
        assert profile.store.path(old) != profile.store.path(current)
        from relay_v02.calibration import (
            dream_cue_calibration_input,
            talk_calibration_input,
            viewer_claim_calibration_input,
            viewer_dream_calibration_input,
        )
        assert [s.input_chars for s in result.samples] == [
            len(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
            for row in backend.probes[:-4]
        ] + [len(talk_calibration_input().prompt), len(dream_cue_calibration_input().prompt),
             len(viewer_claim_calibration_input().prompt), len(viewer_dream_calibration_input().prompt)]
        await backend.close()

    asyncio.run(case())


def test_observed_span_can_cover_first_long_case_but_not_its_own_full_output(tmp_path):
    from relay_v02.budget import STRUCTURED_QUESTION_TOKENS, BudgetTargets
    from relay_v02.llama_backend import THINK_DEV_TOKENS

    class SpanLlama(FakeLlama):
        def _http(self, path, payload=None):
            response = super()._http(path, payload)
            if path == "/v1/chat/completions":
                # Explicit synthetic counters, never estimates based on characters.
                counts = (180, 360, 690, 520, 240, 450, 1000, 1340, 300, 1200, 2000, 1000, 1300, 1450, 800, 500, 580, 590, 600, 610, 620, 630)
                response["usage"]["prompt_tokens"] = counts[len(self.probes) - 1]
            return response

    async def case():
        backend = SpanLlama()
        await backend.connect()
        try:
            return await llama_profile_preparation(tmp_path, RIG).prepare(backend)
        finally:
            await backend.close()

    measured = asyncio.run(case())
    assert measured.stable_context_tokens == 1340 + 14
    short, complete, longest = measured.samples[5:8]
    targets = BudgetTargets(60, 60, THINK_DEV_TOKENS)
    assert complete.input_tokens + THINK_DEV_TOKENS <= measured.stable_context_tokens
    assert longest.input_tokens + THINK_DEV_TOKENS > measured.stable_context_tokens
    assert targets.resolve(measured).think.max_input_chars == complete.input_chars
    assert targets.resolve(measured).question.max_input_chars == measured.samples[9].input_chars
    assert targets.resolve(measured).structured_question.max_input_chars == measured.samples[12].input_chars
    assert targets.resolve(measured).structured_question.max_output_tokens == STRUCTURED_QUESTION_TOKENS
    # Remove the last successful observation. The first long sample's 14
    # generated tokens cannot be promoted into a 256-token reservation.
    reduced = replace(
        measured, samples=measured.samples[:7] + measured.samples[8:], stable_context_tokens=1000 + 14
    )
    assert targets.resolve(reduced).think.max_input_chars == short.input_chars
    with pytest.raises(ValueError, match="insufficient observed THINK"):
        BudgetTargets(60, 60, 1355).resolve(measured)


def test_question_probes_use_ordinary_bound_refs_and_are_deterministic(monkeypatch):
    from relay_v02.calibration import question_calibration_inputs
    from relay_v02.decision import Context
    from relay_v02.llama_think import question_payload
    from relay_v02.think import parse_question

    actual_compile = Context.compile_question
    calls = []
    def compile_question(self, *args, **kwargs):
        request = actual_compile(self, *args, **kwargs)
        calls.append(request)
        return request

    monkeypatch.setattr(Context, "compile_question", compile_question)
    monkeypatch.setattr("sqlite3.connect", lambda *_a, **_k: pytest.fail("live catalog"))
    requests = question_calibration_inputs()
    # The new guide input is compiled from the short case, but measured last
    # so the exact previous thirteen inputs keep their original sequence.
    assert (calls[0], *calls[2:], calls[1]) == requests
    assert requests == question_calibration_inputs()
    assert len(requests) == 6
    short, medium, large, will, will_review, guide = requests
    assert len(guide.external_knowledge_refs) == 2 and not guide.knowledge_refs
    guide_rows = json.loads(guide.prompt)["external_knowledge"]
    assert all(row["purpose_link"]["related_next_refs"] for row in guide_rows)
    assert any(row.get("matching_test_refs") == [] for row in guide_rows)
    assert all(not row.external_knowledge_refs for row in requests[:4])
    assert will_review.external_knowledge_refs and will_review.structured_output
    will_rows = json.loads(will_review.prompt)["external_knowledge"]
    assert any(row.get("matching_test_refs") and row["purpose_link"]["related_long_refs"] for row in will_rows)
    assert len(will_review.prompt) > 2500 and will_review.action_refs and will_review.long_goal_options
    assert will.will_enabled and not will.will_plan_ids
    assert not will_review.will_enabled and len(will_review.will_plan_ids) == 2
    assert will_review.will_complete_ids == (will_review.will_plan_ids[-1],)
    assert len(short.prompt) < len(medium.prompt) < len(large.prompt)
    assert short.missing_target is not None and short.next_goal_refs
    assert medium.action_refs and medium.next_goal_refs and medium.long_goal_options
    assert large.action_refs and large.next_goal_refs and large.long_goal_options
    for request in requests:
        wire = question_payload(request, model="calibration", max_tokens=256)
        assert wire["max_tokens"] == 256 and wire["chat_template_kwargs"] == {"enable_thinking": False}
        assert wire["cache_prompt"] is False and wire["stream"] is False
        data = json.loads(request.prompt)
        assert data["profile"] == "THINK_QUESTION"
        for key, pairs in (("action_options", request.action_refs), ("next_goal_options", request.next_goal_refs),
                           ("long_goal_options", request.long_goal_options)):
            assert set(data.get(key, ())) == {alias for alias, _ in pairs}
            assert all(alias in json.dumps(wire["response_format"]) for alias, _ in pairs)
        valid = '{"result":{"question":"What can I establish?","hypotheses":[],"intent":{"kind":"REFLECT"}}}'
        assert parse_question(request, valid) is not None
        invalid = '{"result":{"question":"What can I establish?","hypotheses":[],"intent":{"kind":"NEXT_GOAL","ref":"req:999"}}}'
        assert parse_question(request, invalid) is None


def test_incomplete_new_profile_never_reuses_legacy_question_ceiling(tmp_path):
    from relay_v02.profile import Measurements, Sample

    async def case():
        backend = FakeLlama()
        await backend.connect()
        try:
            profile = llama_profile_preparation(tmp_path, RIG)
            current = await profile.identify(backend)
            # A profile can contain ordinary QUESTION but still be missing
            # the new typed structured-output evidence.
            missing = Measurements(100, ("A",), (Sample("SELECT", 20, 9, 1), Sample("THINK", 12, 8, 1),
                                   Sample("QUESTION", 26, 18, 1)), 100)
            profile.store.save(current, missing)
            measured = await profile.prepare(backend)
            assert len(backend.probes) == 20 and measured.question_context_tokens is not None
            assert profile.store.load(current) == measured
        finally:
            await backend.close()
    asyncio.run(case())


def test_question_invalid_explicit_wire_blocks_startup_and_profile_publish(tmp_path):
    class NoWorld(MockWorldBody):
        async def connect(self, *_args):
            pytest.fail("WorldBody connected before calibrated QUESTION protocol")

    class OldWire(FakeLlama):
        def _http(self, path, payload=None):
            reply = super()._http(path, payload)
            if path == "/v1/chat/completions" and self.probes[-1]["profile"] == "THINK_QUESTION":
                reply["choices"][0]["message"]["content"] = '{"result":{"question":"old","hypotheses":[]}}'
            return reply

    async def case():
        root = tmp_path / "self"
        create(root, "fixture", [])
        backend = OldWire()
        with pytest.raises(ValueError, match="invalid calibration QUESTION"):
            await start(root, backend, NoWorld(), asyncio.Event(), pytest.fail,
                        profile_preparation=llama_profile_preparation(tmp_path / "profiles", RIG))
        assert len(backend.probes) == 9
        assert not (tmp_path / "profiles").exists()
    asyncio.run(case())


@pytest.mark.parametrize("truncate", [False, True])
def test_will_calibration_reserves_typed_output_without_weakening_length_guard(tmp_path, truncate):
    """HTTP 200 is not enough; only the strictly decoded terminal response qualifies."""
    from relay_v02.budget import STRUCTURED_QUESTION_TOKENS

    class WillLlama(FakeLlama):
        def __init__(self):
            super().__init__()
            self.reservations = []

        def _http(self, path, payload=None):
            response = super()._http(path, payload)
            if path == "/v1/chat/completions":
                context = self.probes[-1]
                structured = bool(context.get("will_enabled") or context.get("will_plan_ids"))
                self.reservations.append(payload["max_tokens"])
                if structured:
                    # Synthetic counter reproduces an output that cannot fit the
                    # old 256-token ceiling. This is not a tokenizer measurement.
                    if truncate or payload["max_tokens"] < 300:
                        response["choices"][0]["finish_reason"] = "length"
                        response["usage"]["completion_tokens"] = payload["max_tokens"]
                    else:
                        response["usage"]["completion_tokens"] = 300
            return response

    async def case():
        backend = WillLlama()
        await backend.connect()
        profile = llama_profile_preparation(tmp_path, RIG)
        try:
            if truncate:
                with pytest.raises(ValueError, match="valid terminal result"):
                    await profile.prepare(backend)
                assert backend.reservations == [1]*4 + [256]*7 + [STRUCTURED_QUESTION_TOKENS]
                assert not list(tmp_path.glob("*.json"))
            else:
                result = await profile.prepare(backend)
                assert backend.reservations == [1]*4 + [256]*7 + [STRUCTURED_QUESTION_TOKENS]*2 + [256, 1, 256, 256, 256, 256, 256]
                assert [s.kind for s in result.samples[8:16]] == ["QUESTION"]*3 + ["STRUCTURED_QUESTION"]*2 + ["QUESTION", "SELECT", "QUESTION"]
        finally:
            await backend.close()

    asyncio.run(case())


def test_v21_changes_combat_goal_select_and_keeps_other_v20_wire(tmp_path, monkeypatch):
    """Preserve the prior calibration wires except the adopted Will purpose/review prompts."""
    from hashlib import sha256

    from relay_v02.calibration import move_intent_calibration_inputs
    from relay_v02.decision import Context

    old = (
        "3de1e53e54e17e29bca0c072eaa091864909858e880ea23b6547fc0279cc7c26",
        "63b4ccca126711ecfaf40e52ca51fcd33e4032f50c220e283d1d114382f5213c",
        "8285e833920f253d55279d96ef200862ec490fdbe1cae39fb4ceeb8488f52f75",
        "3d6dc72eeec99ab642931bf23f27f2c9b8568d473c0012a44e7f458bd56bb17f",
        "5e309b47d0ab7eddbe71ee3c18027d65f4cb631935199acf6c1f3797b9714afe",
        "8924d9609ab7825d8be8fd05da30be62380f93b4b6e26e7f26db1eee42ca306e",
        "b96feaf4adbfb3069ae0b73c73188a2de3ac5b6eee61373b924082e61ed7953a",
        "7819148db923b0784313b7b2d232bad0d7f7ceb3047bfa5c88f3c4eaa1d0e3a9",
        "9ead61ed8d2147874285bbb4e6d9f50fcbf73f3e5ddf478d4187921495621503",
        "23695c7c478a59aa0312698c17e94f0571cc35caf0264a95ca49192bed344cd6",
        "d811d4b279c4a5b8f0fb3ebe8bb39266659a0081e9f492f329f14fbbbbf3936f",
        "46fb6b04ee7ffc5363f14631a7d3eacc4f281064025ed81abbb98ae8340cab8c",
        "ffe0a0e62b41ab533f9aa3bcb20f6a8a8f265d6d91795445719330bcbefce517",
        "8e6b8c9bb786e8a26f66fe2183139e0c4d70f56838f8aef1e171d072d0febb3a",
    )

    class Capture(FakeLlama):
        def __init__(self):
            super().__init__()
            self.payloads = []

        def _http(self, path, payload=None):
            if path == "/v1/chat/completions":
                self.payloads.append(payload)
            return super()._http(path, payload)

    selected_cases = []
    question_cases = []
    real_select, real_question = Context.compile, Context.compile_question

    def capture_select(self, *args, **kwargs):
        result = real_select(self, *args, **kwargs)
        selected_cases.append(result)
        return result

    def capture_question(self, *args, **kwargs):
        result = real_question(self, *args, **kwargs)
        question_cases.append(result)
        return result

    monkeypatch.setattr(Context, "compile", capture_select)
    monkeypatch.setattr(Context, "compile_question", capture_question)
    monkeypatch.setattr("sqlite3.connect", lambda *_a, **_k: pytest.fail("live catalog"))
    selection, request = move_intent_calibration_inputs()
    assert selection == (selected_cases[-1][0], tuple(selected_cases[-1][1]))
    assert request == question_cases[-1]
    assert move_intent_calibration_inputs() == (selection, request)

    async def case():
        backend = Capture()
        await backend.connect()
        try:
            measured = await llama_profile_preparation(tmp_path, RIG).prepare(backend)
            assert len(measured.samples) == len(backend.payloads) == 20
            return backend.payloads
        finally:
            await backend.close()
    payloads = asyncio.run(case())
    assert tuple(sha256(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
                 for row in payloads[:14]) == old
    # Only Will formation/review are purpose-first; the other former wires
    # retain their exact digests and all prior 16 calibration samples still settle.
    assert json.loads(payloads[11]["messages"][1]["content"])["will_enabled"]
    assert json.loads(payloads[12]["messages"][1]["content"])["long_goal_plans"]
    assert all(payloads[i]["messages"][0]["content"].startswith("First consider what future condition")
               for i in (11, 12))
    combat = json.loads(payloads[3]["messages"][1]["content"])
    assert combat["current"]["defense_available"] is True
    from relay_v02.survival import COMBAT_GOAL, THREAT_GOAL
    assert {(row["skill"]["operation"], row["goal_id"])
            for row in combat["options"].values() if isinstance(row, dict)} == {
        ("ATTACK", COMBAT_GOAL), ("MOVE", THREAT_GOAL),
    }
    retreat = [row for row in combat["options"].values()
               if isinstance(row, dict) and row.get("action_motive") == "RETREAT"]
    assert retreat and all(row["skill"]["profile"] == "AUTOMATIC" for row in retreat)
    select, question = payloads[14:16]
    assert select["messages"][1]["content"] == selection[0] and select["max_tokens"] == 1
    assert question["messages"][1]["content"] == request.prompt and question["max_tokens"] == 256
    select_context = json.loads(selection[0])
    offered = [row["exploration_move"] for row in select_context["options"].values()
               if isinstance(row, dict) and row["skill"]["operation"] == "MOVE"]
    assert {row["direction"] for row in offered} == {"forward", "left", "right"}
    assert all(row["first_step"] == "UNCONFIRMED" and row["requires_body_probe"] for row in offered)
    assert {row["qualification_reason"] for row in offered} == {
        "TERRAIN_UNKNOWN", "MODEL_UNSUPPORTED", "PLAN_NO_PROGRESS",
    }
    assert select_context["current"]["step_open"] is None
    evidence = json.loads(request.prompt)["goal"]["review_evidence"]
    assert evidence["reason"] == "ROUTE_UNKNOWN" and evidence["next_walk"] == "UNKNOWN"
    assert {row["qualification"] for row in evidence["directions"]} == {"UNKNOWN", "BLOCKED"}
    assert not request.action_refs and not request.structured_output


@pytest.mark.parametrize("failed_probe", [15, 16, 17, 18, 19, 20])
def test_v18_partial_append_never_publishes_profile(tmp_path, failed_probe):
    class InvalidAppend(FakeLlama):
        def _http(self, path, payload=None):
            response = super()._http(path, payload)
            if path == "/v1/chat/completions" and len(self.probes) == failed_probe:
                response["choices"][0]["message"]["content"] = (
                    "Z" if failed_probe == 15 else '{"result":{"hypotheses":[]}}'
                )
            return response

    async def case():
        backend = InvalidAppend()
        await backend.connect()
        try:
            profile = llama_profile_preparation(tmp_path, RIG)
            with pytest.raises(ValueError, match="invalid calibration QUESTION|invalid calibration TALK|invalid calibration DREAM cue|invalid calibration viewer claim|invalid calibration viewer DREAM cue|valid terminal result"):
                await profile.prepare(backend)
            assert len(backend.probes) == failed_probe
            assert not list(tmp_path.glob("*.json"))
        finally:
            await backend.close()

    asyncio.run(case())

def test_viewer_dream_valid_noop_measures_structure_not_tags(tmp_path, caplog):
    class NoOpDream(FakeLlama):
        def _http(self, path, payload=None):
            response = super()._http(path, payload)
            if path == "/v1/chat/completions" and len(self.probes) == 20:
                response["choices"][0]["message"]["content"] = (
                    '{"result":{"ref":"dialogue:1","claim":null,"cues":[]}}'
                )
            return response

    async def case():
        backend = NoOpDream()
        await backend.connect()
        try:
            profile = llama_profile_preparation(tmp_path, RIG)
            measured = await profile.prepare(backend)
            assert len(backend.probes) == len(measured.samples) == 20
            assert profile.store.load(await profile.identify(backend)) == measured
        finally:
            await backend.close()

    asyncio.run(case())
    assert "cue production unverified" in caplog.text and "'status': 'NO_OP'" in caplog.text



@pytest.mark.parametrize("recall_output,expected", [
    ('{"next":"WAIT"}', "UNQUALIFIED"),
    ('{"next":"END","say":{"ground":["UNKNOWN_VIEWER"],"speech":"もう一度教えて？"},"claim":null}', "UNQUALIFIED"),
    ('{"next":"END","say":{"ground":["OPEN"],"speech":"覚えているよ。"},"claim":null}', "UNQUALIFIED"),
    ('{"next":"END","say":{"ground":["OPEN"],"speech":"はい、ミナさんですね。覚えていますよ。"},"claim":null}', "UNQUALIFIED"),
    ('{"next":"END","say":{"ground":["viewer:2"],"speech":"ミナさん。"},"claim":null}', "INVALID"),
    ('{"result":{"bad":true}}', "INVALID"),
])
def test_viewer_optional_quality_distinct_from_structural_profile(tmp_path, recall_output, expected):
    from relay_v02.llama_profile import probe_viewer_semantics

    class NoPositiveViewer(FakeLlama):
        def _http(self, path, payload=None):
            response = super()._http(path, payload)
            if path == "/v1/chat/completions":
                if len(self.probes) == 21:
                    response["choices"][0]["message"]["content"] = recall_output
                elif len(self.probes) == 22:
                    response["choices"][0]["message"]["content"] = (
                        '{"result":{"ref":"dialogue:1","claim":null,"cues":[]}}'
                    )
            return response

    async def case():
        backend = NoPositiveViewer()
        await backend.connect()
        try:
            profile = llama_profile_preparation(tmp_path, RIG)
            measured = await profile.prepare(backend)
            assert len(measured.samples) == len(backend.probes) == 20
            identity = await profile.identify(backend)
            frozen = profile.store.path(identity).read_bytes()
            rows = []
            await probe_viewer_semantics(backend, rows.append)
            assert len(backend.probes) == 22
            assert [(r["probe"], r["quality"]) for r in rows] == [(21, expected), (22, "UNQUALIFIED")]
            assert rows[0]["raw_synthetic_output"] == recall_output
            assert profile.store.path(identity).read_bytes() == frozen
            assert await profile.prepare(backend) == measured and len(backend.probes) == 22
        finally:
            await backend.close()
        assert backend.restart_safe

    asyncio.run(case())
