"""Cloud CPU-only expression contract and correlated renderer reports."""
import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.aituber import AituberWorld
from relay_v02.disclosure import SharedContext
from relay_v02.llama_think import reply_payload
from relay_v02.shared_reply import CHAT_EXPRESSIONS, validate_chat_expressions
from relay_v02.storage import create, restore
from relay_v02.think import parse_reply
from test_v02_a2 import until
from test_v02_e0_broadcast import SOUL, Proxy, ends
from test_v02_e1_aituber import NONCE, launch, shutdown
from test_v02_shared_reply_grounding import bound_reply, observed, wire


def with_choices(choices, observations=()):
    base = bound_reply(observations)
    prompt = json.loads(base.prompt)
    prompt["available_expressions"] = list(choices)
    return replace(base, prompt=json.dumps(prompt), chat_expressions=choices)


@pytest.mark.parametrize("choice", [None, *CHAT_EXPRESSIONS])
def test_expression_separate_from_natural_fact_rendering(choice):
    source = with_choices(CHAT_EXPRESSIONS, (observed(),))
    raw = wire(basis="OBSERVED", refs=["exp:1"], speech="嬉しかった気がする。", expression=choice)
    answer = parse_reply(source, raw)
    assert answer is not None and answer.shared_utterance.expression == choice
    ordinary = parse_reply(bound_reply((observed(),)),
                           wire(basis="OBSERVED", refs=["exp:1"], speech="嬉しかった気がする。"))
    assert answer.text == ordinary.text
    audit = answer.shared_utterance.audit_view()
    assert audit.get("proposed_expression") == choice
    data = reply_payload(source, model="cpu-proxy", max_tokens=256)
    schema = data["response_format"]["schema"]
    for variant in schema["properties"]["result"]["anyOf"]:
        assert variant["properties"]["expression"]["enum"] == [None, *CHAT_EXPRESSIONS]
    assert "expression" not in str(reply_payload(bound_reply(), model="cpu-proxy", max_tokens=256))


@pytest.mark.parametrize("bad", ["wild", True, 0, [], {}, "sad"])
def test_expression_rejects_unavailable_or_malformed_choice(bad):
    source = with_choices(("happy",))
    assert parse_reply(source, wire(expression=bad)) is None
    assert parse_reply(source, wire()) is None
    assert parse_reply(bound_reply(), wire(expression="happy")) is None


@pytest.mark.parametrize("choices", [["happy"], ("happy", "happy"), ("unknown",), (False,)])
def test_invalid_body_expression_contract_rejected(choices):
    with pytest.raises(ValueError):
        validate_chat_expressions(choices)


@pytest.mark.parametrize("reported", ["happy", "sad", None])
def test_runtime_expression_is_renderer_report_not_playback_proof(tmp_path, reported):
    class Expressive(Proxy):
        async def reply(self, request):
            raw = json.loads(await super().reply(request))
            assert request.chat_expressions == ("neutral", "happy")
            raw["result"]["expression"] = "happy"
            return json.dumps(raw)

    async def run():
        root = tmp_path / "self"
        sid = create(root, SOUL, [])
        version = restore(root).soul.version
        world = AituberWorld("studio", SharedContext(sid, version), nonce=NONCE,
                             chat_expressions=("neutral", "happy"))
        stop, task, session, peer = await launch(root, world, Expressive())
        try:
            request = await peer.comment("こんにちは！")
            for kind in ("chat.start", "chat.delta", "chat.done"):
                message = await peer.next(kind)
                assert message["requestId"] == request
                if kind == "chat.delta":
                    assert set(message["payload"]) == {"text", "role", "emotion"}
                    assert message["payload"]["emotion"] == "happy"
                    text = message["payload"]["text"]
                    assert "happy" not in text and "expression" not in text
            # Wrong request and old session must not attest the requested emotion.
            for extra in ({"request": "old_request"}, {"request": request, "session": "old_session"}):
                await peer.tr("character.message.rendered",
                              {"text": text, "role": "assistant", "emotion": "happy"}, **extra)
            payload = {"text": text, "role": "assistant"}
            if reported is not None:
                payload["emotion"] = reported
            await peer.tr("character.message.rendered", payload, request=request)
            for kind in ("character.speech.start", "character.speech.done"):
                await peer.tr(kind, {"speechSegmentId": "segment", "text": text}, request=request)
            await peer.tr("character.response.done", {"speechSegmentCount": 1}, request=request)
            await until(lambda: len(ends(session)) == 1)
            result = ends(session)[0]["payload"]
            assert result["outcome"] == "UNKNOWN"
            assert result["native_evidence"]["expression_reported"] == (reported == "happy")
            assert result["native_evidence"]["requested_expression"] == "happy"
            assert not result["native_evidence"]["playback_confirmed"]
        finally:
            await shutdown(stop, task)

    asyncio.run(run())
