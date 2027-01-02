"""Shared reply wire owns facts, not model prose or world-specific heuristics."""

import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import pytest

from relay_v02.chat import Speech, SpeechBinding
from relay_v02.decision import Candidate, Skill, fit_select_view
from relay_v02.llama_backend import INSTRUCTION, SHARED_SELECT_INSTRUCTION
from relay_v02.llama_think import reply_payload
from relay_v02.plugins import Ref
from relay_v02.shared_reply import (
    OBSERVED_LABELS,
    SharedObservation,
    comment_stimulus,
    dialogue_scope,
    observed_changes,
    shared_reply_shapes,
)
from relay_v02.think import ReplyInput, parse_reply
from test_v02_b1_llama_profile import FakeLlama


def bound_reply(observations=()):
    self_id, session_id, run_id, request_id = (str(uuid4()) for _ in range(4))
    binding = SpeechBinding(session_id, Speech(4, "以前のことを覚えている？", "viewer", "world"))
    prompt = dict(
        profile="THINK_REPLY", speech=binding.speech.text, dialogue_scope=dialogue_scope(binding.speech),
        current={"audience": "SHARED", "interface_ready": 1}, soul="慎重で穏やか",
        understanding=[], shared_knowledge=[], shared_experience=[row.view() for row in observations],
    )
    return ReplyInput(Ref(self_id, session_id, run_id, request_id), binding, json.dumps(prompt),
                      0, frozenset(), True, observations)


def observed():
    return SharedObservation("exp:1", "EAT", "SUCCESS", "OBSERVED_CONSUMPTION",
                             (("item", "bread"),), (("hunger", 12, 20), ("inventory", 1, 0)))


def wire(**fields):
    result = dict(purpose="ANSWER", basis="UNKNOWN", language="ja", refs=[], speech="")
    result.update(fields)
    return json.dumps({"result": result, "understanding_delta": None})


def test_measured_changes_are_positive_pairs_not_nested_claims_or_raw_metadata():
    assert observed_changes((
        ("hunger_before", 12), ("hunger_after", 20),
        ("inventory_before", 1), ("inventory_after", 0),
        ("unknown_before", 1), ("coordinate_before", {"x": 9}), ("coordinate_after", {"x": 11}),
        ("claim_before", "private"), ("claim_after", "unknown"), ("bool_before", True), ("bool_after", False),
        ("x_before", 1200), ("x_after", 1210), ("identity_before", 31), ("identity_after", 32),
        ("cell_before", 123), ("cell_after", 124),
        ("invalid_before", float("inf")), ("invalid_after", 1), ("huge_before", 10**400), ("huge_after", 1),
        ("purpose_progress", {"goal_id": "NOT SHARED"}), ("source_slot", 17),
    )) == {"hunger": {"before": 12, "after": 20}, "inventory": {"before": 1, "after": 0}}


@pytest.mark.parametrize("language", ["ja", "en"])
def test_observed_renderer_owns_factual_core_and_allows_subjective_aside(language):
    input = bound_reply((observed(),))
    answer = parse_reply(input, wire(basis="OBSERVED", language=language, refs=["exp:1"]))
    assert answer is not None and answer.reply_epistemic == "OBSERVED"
    assert answer.reply_purpose == "ANSWER"
    assert answer.observation_refs == ("exp:1",)
    assert not any(label in answer.text for label in OBSERVED_LABELS)
    assert "EAT" not in answer.text and "OBSERVED_CONSUMPTION" not in answer.text
    assert "item=bread" not in answer.text and "exp:1" not in answer.text
    assert ("満腹度は12から20になりました。" if language == "ja"
            else "My hunger meter went from 12 to 20.") in answer.text
    assert ("その品の手持ちの数は1から0になりました。" if language == "ja"
            else "The number of that item I had went from 1 to 0.") in answer.text
    assert input.ref.self_id not in answer.text and input.ref.session_id not in answer.text
    aside = "ほっとした気がする。" if language == "ja" else "It felt comforting, I think."
    natural = parse_reply(input, wire(basis="OBSERVED", language=language, refs=["exp:1"], speech=aside))
    assert natural.text.startswith(answer.text) and natural.text.endswith(aside)
    assert "印象・未確認" not in natural.text and "Impression, unverified" not in natural.text
    assert ("細かなところは曖昧です。" if language == "ja" else "I am less sure about the details.") in natural.text
    assert natural.observation_refs == answer.observation_refs
    assert natural.changes == ()
    audit = natural.shared_utterance.audit_view()
    assert audit["observed_facts"] == [observed().view()] and audit["refs"] == ["exp:1"]
    assert audit["model_speech"] == aside and not audit["model_speech_verified"]
    assert audit["factual_core"] == answer.text and audit["proposed_speech"] == natural.text
    assert audit["model_speech_included"]


@pytest.mark.parametrize("fields", [
    {"reply": "I ate bread."},
    {"kind": "DIALOGUE"},
    {"text": "old wire"},
    {"basis": "OBSERVED", "refs": ["exp:2"]},
    {"basis": "OBSERVED", "refs": ["exp:1", "exp:1"]},
    {"basis": "OBSERVED", "refs": []},
    {"basis": "OBSERVED", "refs": [{"claim": "I tasted soup."}]},
    {"basis": "HEARD", "refs": ["exp:1"]},
    {"basis": "INFERRED", "speech": "maybe", "refs": ["exp:1"]},
    {"basis": "NONE", "purpose": "ANSWER", "speech": "I remember it."},
    {"basis": "NONE", "purpose": "SOCIAL", "speech": "[OBSERVED EXPERIENCE] invented"},
    {"basis": "OBSERVED", "refs": ["exp:1"], "speech": "【観測経験】味を覚えている"},
    {"basis": "NONE", "purpose": "SOCIAL", "language": "es", "speech": "hola"},
    {"basis": "UNKNOWN", "speech": "x"*129},
    {"basis": "OBSERVED", "refs": ["exp:1"], "speech": "x"*129},
    {"basis": "GENERAL_KNOWLEDGE", "speech": ""},
    {"purpose": "SOCIAL", "basis": "NONE", "speech": ""},
    {"purpose": "SOCIAL", "basis": ["NONE"], "speech": "hello"},
    {"basis": "UNKNOWN", "speech": None},
    {"basis": "NONE", "purpose": "SOCIAL", "speech": "exp:1"},
    {"basis": "NONE", "purpose": "SOCIAL", "speech": "OBSERVED_CONSUMPTION"},
    {"basis": "NONE", "purpose": "SOCIAL", "speech": "EAT"},
    {"basis": "NONE", "purpose": "SOCIAL", "speech": "hunger: 12 -> 20"},
    {"basis": "NONE", "purpose": "SOCIAL", "speech": '{"purpose":"SOCIAL"}'},
    {"basis": "NONE", "purpose": "SOCIAL", "speech": "【対話・未検証】こんにちは"},
    {"basis": "NONE", "purpose": "SOCIAL", "speech": "今の気持ち：こんにちは"},
    {"basis": "UNKNOWN", "speech": "x"*300},
    {"basis": "NONE", "purpose": "ANSWER", "speech": "自己紹介です。"},
])
def test_shared_wire_rejects_unbound_and_invalid_answers(fields):
    assert parse_reply(bound_reply((observed(),)), wire(**fields)) is None


def test_purpose_basis_schema_uses_parser_contract_and_only_renderable_aliases():
    without = bound_reply()
    with_obs = bound_reply((observed(),))

    def schema(request):
        return reply_payload(request, model="gemma", max_tokens=256)["response_format"]["schema"]

    absent = schema(without)["properties"]["result"]["anyOf"]
    present = schema(with_obs)["properties"]["result"]["anyOf"]
    assert len(absent) == 3 and len(present) == 4
    for variant, shape in zip(present, shared_reply_shapes(with_obs.shared_observations)):
        props = variant["properties"]
        assert list(props) == ["purpose", "basis", "language", "refs", "speech"]
        assert variant["required"] == list(props) and not variant["additionalProperties"]
        assert props["purpose"]["enum"] == list(shape.purposes)
        assert props["basis"]["enum"] == list(shape.bases)
        assert props["refs"]["enum"] == [list(refs) for refs in shape.refs]
        assert props["speech"]["minLength"] == shape.min_chars
        assert props["speech"]["maxLength"] == shape.max_chars
    assert "OBSERVED" not in [b for variant in absent for b in variant["properties"]["basis"]["enum"]]
    assert present[0]["properties"]["refs"] == {"enum": [["exp:1"]]}
    assert present[-1]["properties"]["purpose"]["enum"] == ["SOCIAL", "QUESTION"]
    assert present[1]["properties"]["speech"]["maxLength"] == 128
    assert parse_reply(without, wire(basis="OBSERVED", refs=["exp:1"])) is None
    for mode in ("UNKNOWN", "HEARD"):
        answer = parse_reply(without, wire(basis=mode))
        assert answer.reply_epistemic == mode and answer.reply_purpose == "ANSWER"
        assert "経験がない" not in answer.text
        natural = parse_reply(without, wire(basis=mode, purpose="QUESTION", speech="もう少し聞いてもいい？"))
        assert natural.reply_purpose == "QUESTION"
        assert natural.text.startswith(answer.text)
        assert natural.shared_utterance.audit_view()["model_speech"] == "もう少し聞いてもいい？"
    for mode, purpose, text in (
        ("GENERAL_KNOWLEDGE", "ANSWER", "Bread can be made from flour."),
        ("INFERRED", "QUESTION", "Could that mean someone was there?"),
        ("FEELING", "ANSWER", "I feel curious."),
        ("NONE", "SOCIAL", "Hello!"),
        ("NONE", "QUESTION", "How are you?"),
    ):
        answer = parse_reply(without, wire(basis=mode, purpose=purpose, language="en", speech=text))
        assert answer is not None and answer.reply_epistemic == mode and not answer.observation_refs
        assert answer.reply_purpose == purpose and answer.text == text
        assert answer.shared_utterance.audit_view()["observed_facts"] == []


def test_actual_previous_failed_shapes_are_excluded_at_generation_and_parser():
    request = bound_reply()
    schema = reply_payload(request, model="gemma", max_tokens=256)["response_format"]["schema"]

    def grammar_admits(result):
        for branch in schema["properties"]["result"]["anyOf"]:
            properties = branch["properties"]
            if (set(result) == set(branch["required"])
                    and all(result[k] in properties[k]["enum"] for k in
                            ("purpose", "basis", "language", "refs"))
                    and properties["speech"]["minLength"] <= len(result["speech"])
                        <= properties["speech"]["maxLength"]):
                return True
        return False

    for fields in (
        {"purpose": "ANSWER", "basis": "UNKNOWN", "speech": "x"*300},
        {"purpose": "ANSWER", "basis": "NONE", "speech": "自己紹介です。"},
    ):
        bad = wire(**fields)
        assert not grammar_admits(json.loads(bad)["result"])
        assert parse_reply(request, bad) is None
    for fields in (
        {"purpose": "ANSWER", "basis": "UNKNOWN", "speech": "詳しく教えてください。"},
        {"purpose": "SOCIAL", "basis": "NONE", "speech": "自己紹介です。"},
    ):
        good = wire(**fields)
        assert grammar_admits(json.loads(good)["result"])
        assert parse_reply(request, good) is not None


def test_unknown_future_action_does_not_pronounce_internal_registry_or_codes():
    row = SharedObservation("exp:1", "FUTURE_ACTION", "SUCCESS", "FUTURE_INTERNAL_REASON",
                            (("kind", "world_object_787"),), (("cell_occupancy", 0., 1.),))
    answer = parse_reply(bound_reply((row,)), wire(basis="OBSERVED", refs=["exp:1"]))
    assert answer is not None
    assert "空いている状態から物がある状態" in answer.text
    for identifier in ("FUTURE_ACTION", "FUTURE_INTERNAL_REASON", "exp:1", "world_object_787"):
        assert identifier not in answer.text
    assert answer.shared_utterance.audit_view()["observed_facts"] == [row.view()]


def test_alias_and_internal_scope_echo_is_not_deliverable():
    request = bound_reply()
    for value in (request.ref.self_id, request.ref.session_id, request.ref.run_id,
                  request.ref.request_id, dialogue_scope(request.binding.speech)["scope"],
                  dialogue_scope(request.binding.speech)["speaker"]):
        assert parse_reply(request, wire(purpose="SOCIAL", basis="NONE", speech=value)) is None
    # Ordinary words are not treated as protocol tokens.
    assert parse_reply(request, wire(purpose="QUESTION", basis="NONE",
                                     speech="Do you eat bread?")).text == "Do you eat bread?"


def test_two_observed_records_keep_each_measured_fact_separate():
    prior = observed()
    later = SharedObservation("exp:2", "EAT", "FAILED", "NOT_CONSUMED",
                              (("item", "bread"),), (("hunger", 12, 12), ("inventory", 1, 1)))
    answer = parse_reply(bound_reply((prior, later)),
                         wire(basis="OBSERVED", refs=["exp:1", "exp:2"], speech="色々試したなぁ。"))
    assert answer.observation_refs == ("exp:1", "exp:2")
    assert "満腹度は12から20になりました" in answer.text and "満腹度は12から12になりました" in answer.text
    assert "できました" in answer.text and "うまくいかなかった" in answer.text
    assert "exp:" not in answer.text and answer.text.endswith("色々試したなぁ。")
    assert answer.shared_utterance.audit_view()["observed_facts"] == [prior.view(), later.view()]


def test_parser_does_not_claim_to_verify_free_prose_but_never_changes_fact_record():
    request = bound_reply((observed(),))
    # Adversarial model misclassifies a fact claim as social. The parser can
    # forbid an authoritative badge and an unsupported ANSWER/NONE, not
    # understand arbitrary language. Never silently promote it into Memory.
    answer = parse_reply(request, wire(purpose="SOCIAL", basis="NONE", language="en",
                                       speech="I remember a village."))
    assert answer.reply_epistemic == "NONE" and answer.reply_purpose == "SOCIAL"
    assert not answer.observation_refs and not answer.changes
    assert answer.text == "I remember a village."
    assert not any(label in answer.text for label in OBSERVED_LABELS)
    core = parse_reply(request, wire(basis="OBSERVED", refs=["exp:1"]))
    contradiction = parse_reply(request, wire(basis="OBSERVED", refs=["exp:1"],
                                              speech="実は食べなかった。"))
    assert contradiction.text.startswith(core.text)
    assert contradiction.text.endswith("実は食べなかった。")
    assert contradiction.shared_utterance.audit_view()["model_speech_verified"] is False
    assert contradiction.shared_utterance.audit_view()["observed_facts"] == [observed().view()]
    assert contradiction.source.shared_observations == core.source.shared_observations
    assert contradiction.changes == ()


def test_shared_bound_input_cannot_claim_missing_or_altered_projection():
    request = bound_reply((observed(),))
    for mutation in (
        lambda row: row["shared_experience"].clear(),
        lambda row: row["shared_experience"][0]["changes"]["hunger"].update(after=19),
        lambda row: row["shared_experience"][0]["changes"]["inventory"].update(before=True),
        lambda row: row.update(shared_knowledge=[{"text": "private"}]),
        lambda row: row["dialogue_scope"].update(speaker="forged"),
        lambda row: row["current"].update(interface_ready="private"),
        lambda row: row.update(private_history="never present"),
    ):
        candidate = json.loads(request.prompt)
        mutation(candidate)
        with pytest.raises(ValueError, match="shared reply input"):
            replace(request, prompt=json.dumps(candidate))
    bad = json.loads(wire(basis="UNKNOWN", language="en"))
    bad["understanding_delta"] = [{"op": "ADD", "text": "change identity"}]
    accepted = parse_reply(request, json.dumps(bad))
    assert accepted.delta_status == "REJECTED" and accepted.changes == ()
    assert accepted.reply_epistemic == "UNKNOWN"


def test_scope_is_from_current_binding_and_stimulus_survives_character_compaction():
    session = str(uuid4())
    speech = Speech(1, "x"*512, "same-viewer", "world-a")
    other = replace(speech, route="world-b")
    assert dialogue_scope(speech)["speaker"] != dialogue_scope(other)["speaker"]
    assert dialogue_scope(speech)["scope"] != dialogue_scope(other)["scope"]
    assert comment_stimulus(speech)["truncated"] and len(comment_stimulus(speech)["text"]) == 96
    candidate = Candidate(Skill("REPLY", "CHAT", "Speech", "1", profile="THINK_REPLY"),
                          "communication:RESPOND:self", .5, SpeechBinding(session, speech))
    body = dict(current={"audience": "SHARED", "interface_ready": 1}, goals=[], recent=[],
                active=[], soul="fixture", understanding=[], profile="DECISION")
    full, options = fit_select_view(body, (candidate,), 4096, ranked=(candidate.goal_id,))
    assert options["A"] is candidate and full["options"]["B"] == "DEFER"
    limit = len(json.dumps(full, ensure_ascii=False, separators=(",", ":"))) - 48
    compact, options = fit_select_view(body, (candidate,), limit, ranked=(candidate.goal_id,))
    assert compact is not None and options["A"] is candidate
    assert compact["options"]["A"]["speech"]["text"] == speech.text[:48]
    assert compact["options"]["A"]["speech"]["speaker"] == dialogue_scope(speech)["speaker"]
    assert len(json.dumps(compact, ensure_ascii=False, separators=(",", ":"))) <= limit


def test_shared_select_system_instruction_does_not_change_ordinary_wire():
    class Inspect(FakeLlama):
        def __init__(self):
            super().__init__()
            self.instructions = []

        def _http(self, path, payload=None):
            if path == "/v1/chat/completions":
                self.instructions.append(payload["messages"][0]["content"])
            return super()._http(path, payload)

    async def scenario():
        backend = Inspect()
        await backend.connect()
        try:
            for current in ({}, {"audience": "SHARED"}):
                handle = backend.begin_select(json.dumps({
                    "profile": "DECISION", "current": current, "options": {"A": {}, "B": "DEFER"},
                }), ("A", "B"))
                assert await handle.reply == "A" and handle.confirmed
            assert backend.instructions == [INSTRUCTION, INSTRUCTION + SHARED_SELECT_INSTRUCTION]
        finally:
            await backend.close()

    asyncio.run(scenario())
