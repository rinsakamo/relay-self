"""Exercise the staged llama.cpp THINK wire contract through normal CPU Runtime."""

import asyncio
import json
from uuid import uuid4

import pytest

from relay_v02.chat import Speech, SpeechBinding
from relay_v02.llama_backend import BUILD, CONTEXT, THINK_DEV_TOKENS, LlamaBackend
from relay_v02.llama_think import reply_payload
from relay_v02.plugins import Ref
from relay_v02.storage import create
from relay_v02.think import ReplyInput
from test_v02_a2 import until
from test_v02_b4_chat import ChatBody, events, running, seen

MODEL = "relay-gemma"


def envelope(content, *, finish="stop", model=MODEL):
    return {
        "model": model,
        "choices": [
            {"finish_reason": finish, "message": {"role": "assistant", "content": content}}
        ],
    }


@pytest.mark.parametrize("max_tokens", [0, -1, True, 1.0])
def test_requires_explicit_positive_token_budget(max_tokens):
    seed = str(uuid4())
    source = ReplyInput(
        Ref(seed, seed, seed, seed),
        SpeechBinding(seed, Speech(1, "こんにちは", "a", "b")),
        "{}",
        0,
        frozenset(),
    )
    with pytest.raises(ValueError, match="token budget"):
        reply_payload(source, model=MODEL, max_tokens=max_tokens)
    schema = reply_payload(source, model=MODEL, max_tokens=96)["response_format"]["schema"]
    operations = schema["properties"]["understanding_delta"]["anyOf"][1]["items"]["anyOf"]
    assert [op["properties"]["op"]["const"] for op in operations] == ["ADD"]


@pytest.mark.parametrize(
    "kind",
    [
        "success",
        "unknown-id",
        "bad-delta",
        "truncated",
        "reasoning",
        "oversize-output",
        "unobserved",
    ],
)
def test_llama_style_response_reaches_normal_reply_and_delta_paths(tmp_path, kind):
    class FixtureBackend(LlamaBackend):
        def __init__(self):
            super().__init__("http://127.0.0.1:1234", MODEL)
            self.requests = []
            self.calls = []

        def _http(self, path, payload=None):
            self.calls.append(path)
            if path == "/props":
                return dict(
                    build_info=BUILD,
                    model_alias=MODEL,
                    total_slots=1,
                    default_generation_settings={"n_ctx": CONTEXT},
                )
            if path == "/v1/models":
                return {"data": [{"id": MODEL}]}
            if path == "/slots":
                return [{"n_ctx": CONTEXT, "is_processing": False}]
            if path == "/apply-template":
                return {"prompt": "Q:"}
            if path == "/tokenize":
                return {"tokens": [{"id": ord(c), "piece": c} for c in payload["content"]]}
            assert path == "/v1/chat/completions"
            context = json.loads(payload["messages"][1]["content"])
            if "grammar" in payload:
                (label,) = [
                    key
                    for key, value in context["options"].items()
                    if isinstance(value, dict) and value["skill"]["operation"] == "CHAT"
                ]
                result = envelope(label, finish="length")
                result["usage"] = {"completion_tokens": 1, "prompt_tokens": 2}
                return result
            self.requests.append(payload)
            (known,) = [entry["id"] for entry in context["understanding"]]
            delta = [
                {
                    "op": "MODIFY",
                    "id": str(uuid4()) if kind == "unknown-id" else known,
                    "text": "屋根は赤。",
                    "epistemic_status": "OBSERVED" if kind == "unobserved" else "REMEMBERED",
                }
            ]
            result = json.dumps(
                {
                    "result": {"reply": "赤い屋根の続きをやろう。"},
                    "understanding_delta": {} if kind == "bad-delta" else delta,
                }
            )
            reply = envelope(result, finish="length" if kind == "truncated" else "stop")
            reply["usage"] = {
                "prompt_tokens": 2,
                "completion_tokens": THINK_DEV_TOKENS + 1 if kind == "oversize-output" else 44,
            }
            if kind == "reasoning":
                reply["choices"][0]["message"]["reasoning"] = "unexpected reasoning"
            return reply

    async def case():
        root = tmp_path / "self"
        create(root, "模擬Self", ["屋根は青だと思う。", "予算外" * 2600])
        backend, body = FixtureBackend(), ChatBody()
        stop, worker, session = await running(root, backend, body)
        try:
            before = session.individual.understanding.revision
            visible = session.individual.understanding.entries[0]["id"]
            await seen(session, body, Speech(5, "屋根は赤だよ。", "speaker-1", "private-route"))
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (payload,) = backend.requests
            assert json.loads(payload["messages"][1]["content"])["speech"] == "屋根は赤だよ。"
            assert "private-route" not in json.dumps(payload)
            assert payload["chat_template_kwargs"] == {"enable_thinking": False}
            assert payload["max_tokens"] == THINK_DEV_TOKENS and payload["stream"] is False
            schema = payload["response_format"]["schema"]["properties"]["understanding_delta"]
            assert schema["anyOf"][1]["items"]["anyOf"][1]["properties"]["id"]["enum"] == [visible]
            (run,) = events(session, "RUN_ENDED")
            assert backend.calls.count("/v1/chat/completions") == 2
            assert backend.calls[-2:] == ["/v1/chat/completions", "/slots"]
            if kind in ("truncated", "reasoning", "oversize-output"):
                assert not body.sent and run["reason"] == "NO_CHAT_REPLY"
            else:
                assert body.sent[0][1] == "赤い屋根の続きをやろう。"
                assert (
                    run["understanding_update"]
                    == {
                        "success": "APPLIED",
                        "unknown-id": "REJECTED",
                        "unobserved": "REJECTED",
                        "bad-delta": "INVALID",
                    }[kind]
                )
            assert session.individual.understanding.revision == before + (kind == "success")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("fault", ["lost-response", "wrong-model", "oversize-input"])
def test_think_uses_shared_stop_proof_and_output_reservation(monkeypatch, fault):
    backend = LlamaBackend("http://127.0.0.1:1234", MODEL)
    seed = str(uuid4())
    source = ReplyInput(
        Ref(seed, seed, seed, seed),
        SpeechBinding(seed, Speech(1, "hi", "a", "b")),
        "{}",
        0,
        frozenset(),
    )
    calls = []

    def http(path, payload=None):
        calls.append(path)
        if path == "/apply-template":
            return {"prompt": "Q:"}
        if path == "/tokenize":
            count = CONTEXT - THINK_DEV_TOKENS + 1 if fault == "oversize-input" else 2
            return {"tokens": [{"id": 1, "piece": "Q"}] * count}
        assert path == "/v1/chat/completions"
        if fault == "lost-response":
            raise ConnectionError("lost response")
        return envelope('{"result":{"reply":"hi"},"understanding_delta":null}', model="wrong")

    async def case():
        monkeypatch.setattr(backend, "_check_server", lambda: None)
        monkeypatch.setattr(backend, "_http", http)
        await backend.connect()
        handle = backend.begin_reply(source)
        if fault == "oversize-input":
            with pytest.raises(ValueError, match="context"):
                await handle.reply
            assert "/v1/chat/completions" not in calls and await handle.stop()
        else:
            with pytest.raises(ConnectionError):
                await handle.reply
            assert "/slots" not in calls and not await handle.stop()
            prompt = '{"profile":"DECISION","options":{"A":"DEFER"}}'
            with pytest.raises(ConnectionError, match="stop unconfirmed"):
                backend.begin_select(prompt, ("A",))
        await backend.close()

    asyncio.run(case())
