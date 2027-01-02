"""Use the actual closed Studio phone route and CPU proxy cognition, no real LAN."""

import asyncio
import json
from ipaddress import IPv4Interface
from uuid import uuid4

import pytest

from relay_v02.chat import Speech, SpeechBinding, recent_dialogue
from relay_v02.console_login import set_password
from relay_v02.console_settings import LanEndpoint, session_store
from relay_v02.state import Continuity
from relay_v02.storage import create, restore
from relay_v02.studio_runner import StudioStartup, studio_session
from test_v02_e0_broadcast import PRIVATE, SOUL, Proxy
from test_v02_e2_studio_session import inprocess_control  # noqa: F401
from test_v02_e6_phone_boundary import call, token


def uid():
    return str(uuid4())


def test_recent_dialogue_scope_pair_and_restore():
    c = Continuity()
    session = uid()
    c.session_started(session)

    def hear(seq, speaker, route, text):
        c.record(
            session,
            "SPEECH_CONTACT_OBSERVED",
            "Perception",
            dict(
                target=speaker,
                speech_sequence=seq,
                frame_sequence=seq,
                route=route,
                response_to=None,
                text=text,
            ),
        )

    def sent(seq, speaker, route, text):
        c.record(
            session,
            "SPEECH_SENT",
            "Execution",
            dict(target=speaker, route=route, speech_sequence=seq, text=text, request_id=uid()),
        )

    sent(1, "A", "world", "orphan")
    hear(2, "A", "world", "name A")
    sent(2, "A", "world", "hello A")
    hear(3, "B", "world", "B secret")
    sent(3, "B", "world", "reply B")
    hear(4, "A", "other", "other scope")
    sent(4, "A", "other", "other reply")
    hear(5, "A", "world", "deferred")
    hear(6, "A", "world", "second")
    sent(6, "A", "world", "second reply")
    hear(7, "A", "world", "current")
    c = Continuity.restore(c.export())
    binding = SpeechBinding(session, Speech(7, "current", "A", "world"))
    values = recent_dialogue(binding, c.history)
    assert [v.view() for v in values] == [
        {"viewer": "name A", "self": "hello A"},
        {"viewer": "deferred"},
        {"viewer": "second", "self": "second reply"},
    ]
    assert all(row.matches(binding) and row.input_event_id for row in values)
    assert recent_dialogue(SpeechBinding(uid(), binding.speech), c.history) == ()
    assert (
        recent_dialogue(SpeechBinding(session, Speech(7, "current", "C", "world")), c.history) == ()
    )


def test_actual_phone_dialogue_and_durable_correction(tmp_path, monkeypatch, inprocess_control):  # noqa: F811
    async def scenario():
        root = tmp_path / "self"
        sid = create(root, SOUL, [PRIVATE])
        before = restore(root)
        cfg = tmp_path / "studio.toml"
        cfg.write_text("fixture")
        for local in (True, False):
            set_password(session_store(root, cfg, local_http=local), "test-only-strong-password")
        lan = LanEndpoint(
            IPv4Interface("192.168.50.10/24"), *(tmp_path / n for n in ("cert", "key", "ca"))
        )
        monkeypatch.setattr(
            LanEndpoint,
            "tls",
            lambda self: dict(ssl_certfile=str(self.cert), ssl_keyfile=str(self.key)),
        )
        world = StudioStartup("test", sid, before.soul.version, relationships=True)
        known = {}
        seen = []

        class MemoryProxy(Proxy):
            async def reply(self, request):
                self.replies.append(request)
                data = json.loads(request.prompt)
                seen.append(data)
                assert PRIVATE not in request.prompt
                speech = data["speech"]
                claim = None
                if speech == "名前はリナです":
                    assert "viewer_facts" not in data and "recent_dialogue" not in data
                    claim = {"attribute": "名前", "value": "リナ", "quote": "名前はリナです"}
                    reply = "リナさん、よろしくね。"
                elif speech == "名前はケンです":
                    assert "リナ" not in request.prompt
                    claim = {"attribute": "名前", "value": "ケン", "quote": "名前はケンです"}
                    reply = "ケンさん、よろしくね。"
                elif speech == "私の名前は？":
                    assert data["viewer_facts"][0]["value"] == "リナ"
                    assert data["recent_dialogue"][-1] == {
                        "viewer": "名前はリナです",
                        "self": "リナさん、よろしくね。",
                    }
                    assert "ケン" not in request.prompt
                    reply = "リナさんだね。"
                elif speech == "名前はリノです。訂正するね":
                    assert data["viewer_facts"][0]["value"] == "リナ"
                    claim = {"attribute": "名前", "value": "リノ", "quote": "名前はリノです"}
                    reply = "リノさん、覚え直すね。"
                elif speech == "僕の名前は？":
                    assert (
                        data["viewer_facts"][0]["value"] == "ケン" and "リノ" not in request.prompt
                    )
                    reply = "ケンさんだね。"
                elif speech == "私の訂正した名前、覚えてる？":
                    name = data["viewer_facts"][0]
                    assert (
                        name["value"] == "リノ"
                        and name["corrected"]
                        and name["epistemic_status"] == "HEARD"
                    )
                    assert "ケン" not in request.prompt
                    reply = "リノさんだよね。"
                elif speech == "もう一回、話の続きを":
                    assert data["viewer_facts"][0]["value"] == "リノ"
                    assert data["recent_dialogue"][-1] == {"viewer": "未返信の話"}
                    reply = "未返信の話の続きだね。"
                elif speech == "再会。私の名前覚えてる？":
                    assert (
                        "recent_dialogue" not in data and data["viewer_facts"][0]["value"] == "リノ"
                    )
                    assert "ケン" not in request.prompt
                    reply = "リノさん、また会えたね。"
                else:
                    raise AssertionError(speech)
                return json.dumps(
                    {
                        "result": {
                            "purpose": "SOCIAL",
                            "basis": "NONE",
                            "language": "ja",
                            "refs": [],
                            "speech": reply,
                            "expression": None,
                        },
                        "understanding_delta": None,
                        "dialogue_claim": claim,
                    },
                    ensure_ascii=False,
                )

        async def once(reopening=False):
            backend = MemoryProxy()
            running = asyncio.Event()

            async def local(app, port, stop):
                running.set()
                await stop.wait()

            async def phone(app, port, stop, endpoint, tls):
                await running.wait()
                status, headers, _ = await call(
                    app, "/api/auth/login", form={"password": "test-only-strong-password"}
                )
                assert status == 200
                cookie = token(headers)

                async def state():
                    code, _, data = await call(app, "/api/studio/status", cookie=cookie)
                    assert code == 200
                    return data

                s = await state()
                session = s["session_id"]

                async def post(path, **fields):
                    code, _, resp = await call(
                        app,
                        "/api/studio/" + path,
                        cookie=cookie,
                        form={"session_id": session, **fields},
                    )
                    assert code == 200, resp
                    return resp

                if not reopening:
                    for k in ("A", "B"):
                        known[k] = (await post("viewer/admit", display_name="同名"))["handle"]
                else:
                    assert {v["handle"] for v in s["viewers"]} == set(known.values())

                async def say(who, text, *, defer=False):
                    backend.defer = defer
                    ticket = (await post("comment", handle=known[who], text=text))["sequence"]
                    async with asyncio.timeout(4):
                        while True:
                            row = await state()
                            item = next(r for r in row["comments"] if r["sequence"] == ticket)
                            if item["status"] in ("SENT", "DECLINED"):
                                assert item["status"] == ("DECLINED" if defer else "SENT")
                                if not defer:
                                    assert any(
                                        o["response_to"] == item["speech_sequence"]
                                        for o in row["outputs"]
                                    )
                                return
                            await asyncio.sleep(0.005)

                if reopening:
                    await say("A", "再会。私の名前覚えてる？")
                else:
                    await say("A", "名前はリナです")
                    await say("B", "名前はケンです")
                    await say("A", "私の名前は？")
                    await say("A", "名前はリノです。訂正するね")
                    await say("B", "僕の名前は？")
                    await say("A", "私の訂正した名前、覚えてる？")
                    await say("A", "未返信の話", defer=True)
                    await say("A", "もう一回、話の続きを")
                assert all(v["recent"] == [] and v["understanding"] == [] for v in backend.selects)
                stop.set()

            await studio_session(
                root,
                cfg,
                8765,
                world,
                backend,
                serve=local,
                lan=lan,
                lan_port=8876,
                serve_lan_listener=phone,
                signals=False,
            )

        await once()
        # The same Self may switch to a resting physical Body and run its
        # existing ordinary DREAM. Viewer-specific HEARD facts must survive,
        # but must not be flattened into the unrelated physical DREAM input.
        from test_v02_a2 import until
        from test_v02_b4_chat import running
        from test_v02_c2_dream import DreamBackend, RestBody, dream_end

        class PrivateReview(DreamBackend):
            def _http(self, path, payload=None):
                if path == "/v1/chat/completions" and "grammar" not in payload:
                    data = json.loads(payload["messages"][1]["content"])
                    if "dialogue" in data:
                        self.requests.append(payload)
                        return {"model": self.model, "choices": [{"finish_reason": "stop", "message": {
                            "role": "assistant", "content": json.dumps({"result": {"ref": "dialogue:1",
                            "claim": None, "cues": ["呼び名"]}}, ensure_ascii=False)}}],
                            "usage": {"prompt_tokens": 3, "completion_tokens": 30}}
                return super()._http(path, payload)

        dream_body, dream_backend = RestBody(), PrivateReview(choose_rest=True, result="unchanged")
        stop, worker, physical = await running(root, dream_backend, dream_body)
        try:
            await until(lambda: dream_end(physical) is not None)
            assert dream_end(physical)["reason"] == "DREAM_REVIEWED"
            assert dream_end(physical)["dream_reviewed_dialogue"]
            assert dream_end(physical)["dream_dialogue_cue_count"] == 1
            request, = dream_backend.requests
            data = json.loads(request["messages"][1]["content"])
            assert data["subjects"] == [] and "experiences" not in data
            assert list(data["dialogue"]) == ["dialogue:1"]
            assert "リノ" not in json.dumps(data, ensure_ascii=False)
            assert "ケン" not in json.dumps(data, ensure_ascii=False)
        finally:
            dream_body.allow_rest_end.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
        await once(reopening=True)
        after = restore(root)
        assert after.self_id == sid and after.soul == before.soul
        assert [e["text"] for e in after.understanding.entries] == [
            e["text"] for e in before.understanding.entries
        ]
        assert len([e for e in after.continuity.history if e["event_type"] == "SPEECH_SENT"]) == 8
        assert len(seen) == 8

    asyncio.run(scenario())


def test_claim_wire_exact_quote_and_scope_is_optional_not_reply_authority():
    from dataclasses import replace

    from relay_v02.dialogue_memory import DialogueFact
    from relay_v02.llama_think import reply_payload
    from relay_v02.shared_reply import dialogue_scope
    from relay_v02.think import parse_reply
    from test_v02_shared_reply_grounding import bound_reply, wire

    base = bound_reply()
    binding = SpeechBinding(base.binding.session_id, Speech(5, "私はリナです", "viewer", "world"))
    prompt = json.loads(base.prompt)
    prompt.update(speech=binding.speech.text, dialogue_scope=dialogue_scope(binding.speech))
    prior = DialogueFact(
        "world", "viewer", "好きな食べ物", "りんご", 1, "FRESH", False, "りんごは嫌い"
    )
    prompt["viewer_facts"] = [prior.view()]
    source = replace(
        base,
        binding=binding,
        prompt=json.dumps(prompt),
        viewer_facts=(prior,),
        dialogue_claim_enabled=True,
    )
    schema = reply_payload(source, model="proxy", max_tokens=256)["response_format"]["schema"]
    fields = schema["properties"]["dialogue_claim"]["anyOf"][1]["properties"]
    assert [fields[k]["maxLength"] for k in ("attribute", "value", "quote")] == [20, 32, 64]
    assert all(
        v["properties"]["speech"]["maxLength"] <= 96
        for v in schema["properties"]["result"]["anyOf"]
    )
    assert (
        prior.view()["quote"] == "りんごは嫌い" and prior.view()["interpretation"] == "UNVERIFIED"
    )
    result = json.loads(wire(purpose="SOCIAL", basis="NONE", speech="リナさん、こんにちは。"))
    result["dialogue_claim"] = {"attribute": "名前", "value": "リナ", "quote": "私はリナです"}
    reply = parse_reply(source, json.dumps(result))
    assert reply.dialogue_claim_status == "PROPOSED" and reply.dialogue_claim.value == "リナ"
    result["dialogue_claim"]["quote"] = "私の名前はリナだと前に教えた"
    reject = parse_reply(source, json.dumps(result))
    assert (
        reject.text == reply.text
        and reject.dialogue_claim is None
        and reject.dialogue_claim_status == "REJECTED"
    )
    result["dialogue_claim"] = None
    assert parse_reply(source, json.dumps(result)).dialogue_claim is None
    result["result"]["speech"] = "a" * 97
    assert parse_reply(source, json.dumps(result)) is None
    with pytest.raises(ValueError):
        replace(source, viewer_facts=(replace(prior, speaker="other"),))
    with pytest.raises(ValueError):
        replace(source, dialogue_claim_enabled=False)
