"""Body-observed open floor is not a received message, and L1 is free."""
import asyncio
import json

import pytest

from relay_v02.disclosure import SharedContext
from relay_v02.llama_think import reply_payload
from relay_v02.storage import create, restore
from relay_v02.studio_body import StudioWorld
from test_v02_a2 import until
from test_v02_e0_broadcast import Proxy, close, running


class Initiating(Proxy):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.result = {"purpose": "SOCIAL", "basis": "NONE", "language": "ja",
                       "refs": [], "speech": "こんにちは、みんなは元気？"}

    async def reply(self, request):
        self.replies.append(request)
        result = {**self.result, **({"expression": None} if request.chat_expressions else {})}
        return json.dumps({"result": result, "understanding_delta": None})


@pytest.mark.parametrize("defer", [False, True])
def test_optional_self_initiated_opening(tmp_path, defer):
    async def case():
        root = tmp_path / "self"
        identity = create(root, "話すのが好き", ["private-motive"])
        body = StudioWorld("closed", SharedContext(identity, restore(root).soul.version))
        backend = Initiating(defer=defer)
        stop, task, session = await running(root, body, backend)
        try:
            await asyncio.sleep(.03)
            assert not backend.selects and not body.sent
            assert not backend.replies
            with pytest.raises(ValueError):
                body.open_floor(session_id=session.session_id)
            viewer = body.admit_viewer("仮の視聴者", session_id=session.session_id)
            seq = body.open_floor(session_id=session.session_id)
            with pytest.raises(ValueError):
                body.open_floor(session_id=session.session_id)
            await session.perception.wait_through(seq)
            await until(lambda: body._floor is None)
            assert len(backend.selects) == 1
            assert ("private-motive" not in json.dumps(backend.selects))
            if defer:
                assert not body.sent and not backend.replies
            else:
                assert len(body.sent) == len(backend.replies) == 1
                assert body.sent[0].response_to is None
                data = json.loads(backend.replies[0].prompt)
                assert data["dialogue_scope"]["autonomous"] is True
                assert data["dialogue_scope"]["speaker"] is None
                assert "private-motive" not in json.dumps(data)
                payload = reply_payload(backend.replies[0], model="mock", max_tokens=256)
                assert "NOT a viewer request" in json.dumps(payload)
            await asyncio.sleep(.03)
            assert len(backend.selects) == 1
            body.revoke_viewer(viewer, session_id=session.session_id)
            with pytest.raises(ValueError):
                body.open_floor(session_id=session.session_id)
            assert not any(e["event_type"] in ("SPEECH_CONTACT_OBSERVED", "SPEECH_RESPONSE_OBSERVED")
                           for e in session.individual.continuity.history)
        finally:
            await close(stop, task)
    asyncio.run(case())


def test_queued_viewer_follows_open_floor_and_stopped_floor_is_stale(tmp_path):
    from uuid import uuid4

    from relay_v02.chat import SpeechBinding
    from relay_v02.plugins import Ref

    async def case():
        identity = create(tmp_path / "self", "話すのが好き", [])
        body = StudioWorld("closed", SharedContext(identity, restore(tmp_path / "self").soul.version))
        session = str(uuid4())
        await body.connect(identity, session)
        await body.observe()
        viewer = body.admit_viewer("A", session_id=session)
        with pytest.raises(ValueError):
            body.open_floor(session_id=str(uuid4()))
        seq = body.open_floor(session_id=session)
        body.submit_comment(viewer, "質問？", session_id=session)
        assert body.studio_status()["comments"][0]["status"] == "QUEUED"
        frame = await body.observe()
        assert frame.sequence == seq and frame.speech == ()
        binding = SpeechBinding(session, frame.speaking_opportunity)
        ref = Ref(identity, session, str(uuid4()), str(uuid4()))
        result = await body.send_chat(binding, "みんなこんにちは", ref, expression="happy")
        assert result.status == "SENT"
        assert body.sent[0].response_to is None
        assert body.sent[0].expression == "happy"
        duplicate = await body.send_chat(binding, "再送", ref)
        assert duplicate.status == "REJECTED"
        queued = await body.observe()
        assert queued.speaking_opportunity is None and len(queued.speech) == 1
        assert body.decline_chat(SpeechBinding(session, queued.speech[0]))
        body.open_floor(session_id=session)
        opening = await body.observe()
        closing = SpeechBinding(session, opening.speaking_opportunity)
        assert body.stop_studio(session)
        denied = await body.send_chat(closing, "停止後", Ref(identity, session, str(uuid4()), str(uuid4())))
        assert denied.status == "REJECTED" and len(body.sent) == 1
        assert not body.studio_status()["floor_open"]
        await body.close()
    asyncio.run(case())


@pytest.mark.parametrize("purpose,basis", [("ANSWER", "GENERAL_KNOWLEDGE"), ("SOCIAL", "HEARD")])
def test_no_fabricated_viewer_request_or_hearing(tmp_path, purpose, basis):
    async def case():
        identity = create(tmp_path / "self", "話すのが好き", [])
        body = StudioWorld("closed", SharedContext(identity, restore(tmp_path / "self").soul.version))
        backend = Initiating()
        backend.result.update(purpose=purpose, basis=basis)
        stop, task, session = await running(tmp_path / "self", body, backend)
        try:
            body.admit_viewer("A")
            seq = body.open_floor()
            await session.perception.wait_through(seq)
            await until(lambda: body._floor is None)
            assert len(backend.replies) == 1 and not body.sent
        finally:
            await close(stop, task)
    asyncio.run(case())


def test_expired_floor_retires_without_phantom_contact_and_releases_queue():
    async def case():
        from uuid import uuid4

        from relay_v02.chat import SpeechBinding
        from relay_v02.plugins import Ref

        sid, session = str(uuid4()), str(uuid4())
        body = StudioWorld("expiry", SharedContext(sid, "0" * 64), offer_seconds=.15)
        await body.connect(sid, session)
        await body.observe()
        try:
            viewer = body.admit_viewer("one")
            body.open_floor(session_id=session)
            old = SpeechBinding(session, (await body.observe()).speaking_opportunity)
            body.submit_comment(viewer, "next after expiry")
            await until(lambda: not body.studio_status()["floor_open"])
            fresh = SpeechBinding(session, (await body.observe()).speech[0])
            assert not body.sent
            assert (await body.send_chat(old, "stale", Ref(sid, session, str(uuid4()), str(uuid4())))).status == "REJECTED"
            assert fresh.speech.text == "next after expiry"
            assert body.decline_chat(fresh)
        finally:
            await body.close()
        assert not body._offer_tasks

    asyncio.run(case())
