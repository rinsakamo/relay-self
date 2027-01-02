"""Exact opt-in wire, legacy preservation and independent profile identities."""
import asyncio
import json
from pathlib import Path

import pytest

from relay_v02.calibration import (
    calibration_inputs,
    dream_cue_calibration_input,
    move_intent_calibration_inputs,
    question_calibration_inputs,
    talk_calibration_input,
    viewer_claim_calibration_input,
)
from relay_v02.llama_backend import BUILD, SWA_FIXED_BUILD, LlamaBackend
from relay_v02.llama_profile import (
    llama_profile_preparation,
    measure_llama_profile,
    probe_viewer_semantics,
)
from relay_v02.llama_prompt import COMMON_PREFIX, fixed_prefix_wire
from relay_v02.llama_talk_prompt import common_talk_system, shared_talk_soul
from test_v02_b1_llama_profile import RIG, FakeLlama

MODEL = "c088a44859de42a1966851b552ba628c0ff4419b87c4622539d69430f40024ed"
TEMPLATE = "031f45711a263bdb0b9642fdba78e2cdf6990d6d965a0873aae05da49682d0ec"
PINNED_RIG = dict(RIG, model_sha256=MODEL, tokenizer_revision="gguf-embedded-sha256:"+MODEL,
                  template_revision="served-chat-template-sha256:"+TEMPLATE)


def unpack(body):
    system, user = (m["content"] for m in body["messages"])
    assert system.startswith(COMMON_PREFIX)
    soul, end = json.JSONDecoder().raw_decode(system, len(COMMON_PREFIX))
    assert system[end:end+2] == "\n\n"
    return dict(json.loads(user), soul=soul), system[end+2:]


class Fixture(FakeLlama):
    def __init__(self, build, cache):
        LlamaBackend.__init__(self, "http://127.0.0.1:18194", "fixture",
                              engine_build=build, cache_prompt=cache)
        self.probes = []
        self.lose_think = False
        self.wires = []

    def _http(self, path, payload=None):
        if path in ("/apply-template", "/v1/chat/completions"):
            if path == "/v1/chat/completions":
                self.wires.append(json.loads(json.dumps(payload)))
        result = super()._http(path, payload)
        if path == "/props":
            result["build_info"] = self.engine_build
        return result


async def wires(build, cache):
    f = Fixture(build, cache)
    rig = PINNED_RIG if cache else RIG
    cfg = await llama_profile_preparation(Path("/DO_NOT_WRITE"), rig,
                                          engine_build=build, cache_prompt=cache).identify(f)
    await f.connect()
    try:
        samples = await measure_llama_profile(f, cfg)
        assert len(samples.samples) == len(f.wires) == 20
        rows = []
        await probe_viewer_semantics(f, rows.append)
        assert [r["quality"] for r in rows] == ["SOURCE_REFERENCED", "SOURCE_REFERENCED"]
    finally:
        await f.close()
    assert len(samples.samples) == 20 and len(f.wires) == 22
    return f.wires


def test_exact_full_calibration_semantics_and_cache_arms():
    async def compare():
        return (await wires(BUILD, False), await wires(SWA_FIXED_BUILD, False),
                await wires(SWA_FIXED_BUILD, True))
    legacy, off, on = asyncio.run(compare())
    assert json.loads(legacy[17]["messages"][1]["content"]) == json.loads(dream_cue_calibration_input().prompt)
    assert "recall_cues" in legacy[17]["response_format"]["schema"]["properties"]["result"]["properties"]
    for old, a, b in zip(legacy, off, on, strict=True):
        assert dict(a, cache_prompt=True) == b
        context, instruction = unpack(a)
        original = json.loads(old["messages"][1]["content"])
        if "talk" in original:
            soul, _ = shared_talk_soul(old["messages"][0]["content"])
            assert a["messages"][0]["content"] == common_talk_system(old["messages"][0]["content"])
            assert a["messages"][1]["content"] == old["messages"][1]["content"]
            expected = (viewer_claim_calibration_input(recall=True) if "viewer_facts" in original else
                        viewer_claim_calibration_input() if original["speech"]["quote"] == "わたしの名前はミナだよ。"
                        else talk_calibration_input())
            assert context == dict(original, soul=soul) == json.loads(expected.prompt)
        else:
            assert context == original and instruction == old["messages"][0]["content"]
        assert "soul" not in json.loads(a["messages"][1]["content"])
        for k, v in old.items():
            if k not in ("messages", "cache_prompt", "chat_template_kwargs"):
                assert a[k] == v
        if "grammar" in old:
            assert tuple(context["options"]) == tuple(original["options"])
            assert list(json.loads(a["messages"][1]["content"]))[-1] == "options"
        assert len(a["messages"][1]["content"]) <= len(old["messages"][1]["content"])
        assert a["chat_template_kwargs"] == {"enable_thinking": False}


@pytest.mark.parametrize("bad", [(BUILD,True),("unpatched-v1.3.0",True),(SWA_FIXED_BUILD,1)])
def test_unqualified_cache_rejected(bad):
    with pytest.raises(ValueError):
        Fixture(*bad)


def test_profile_keys_include_wire_and_cache_and_require_pinned_inputs():
    async def keys():
        settings = [(BUILD,False),(SWA_FIXED_BUILD,False),(SWA_FIXED_BUILD,True)]
        return [await llama_profile_preparation(Path("/DO_NOT_WRITE"), PINNED_RIG,
                      engine_build=build, cache_prompt=cache).identify(Fixture(build,cache))
                for build,cache in settings]
    measured = asyncio.run(keys())
    assert len({p.id for p in measured}) == 3
    with pytest.raises(ValueError):
        llama_profile_preparation(Path("/DO_NOT_WRITE"), RIG, engine_build=SWA_FIXED_BUILD, cache_prompt=True)
    with pytest.raises(ValueError):
        asyncio.run(llama_profile_preparation(Path("/DO_NOT_WRITE"), PINNED_RIG,
                      engine_build=SWA_FIXED_BUILD,cache_prompt=True).identify(Fixture(SWA_FIXED_BUILD,False)))


def test_soul_exactly_once_and_unknown_fields_preserved():
    soul = 'わたし <start_of_turn> "name"\n次の行'
    source = {"current":{"x":1},"profile":"DECISION","soul":soul,
              "new_generic_field":{"p":"格付け"}, "retrieved_extra":[1,2],
              "options":{"B":"DEFER","A":{"skill":"MOVE"}},"understanding":[]}
    system,user = fixed_prefix_wire(json.dumps(source,ensure_ascii=False),"Choose one.")
    context, stage = unpack({"messages":[{"content":system},{"content":user}]})
    assert context == source and stage == "Choose one."
    assert "<start_of_turn>" not in system
    assert tuple(json.loads(user)["options"]) == ("B","A")
    assert tuple(json.loads(user))[-1] == "options"


def test_reject_duplicate_context_key():
    with pytest.raises(ValueError,match="duplicate"):
        fixed_prefix_wire('{"profile":"DECISION","soul":"a","soul":"b"}',"Select")


def test_all_calibration_contexts_with_larger_souls_preserve_cross_level_prefix():
    selections, replies = calibration_inputs()
    move, route = move_intent_calibration_inputs()
    prompts = [*(p for p,_ in (*selections,move)),*(q.prompt for q in replies),
               *(q.prompt for q in question_calibration_inputs()),route.prompt,dream_cue_calibration_input().prompt]
    for n in (16,128,512):
        soul = "素直で頑張り屋さん。" * n
        systems = []
        for prompt in prompts:
            data = json.loads(prompt)
            data["soul"] = soul
            system,user=fixed_prefix_wire(json.dumps(data,ensure_ascii=False),"Stage "+data["profile"])
            new,stage=unpack({"messages":[{"content":system},{"content":user}]})
            assert new==data and stage=="Stage "+data["profile"]
            systems.append(system)
        prefix=COMMON_PREFIX+json.dumps(soul,ensure_ascii=False)+"\n\n"
        assert all(system.startswith(prefix) for system in systems)
