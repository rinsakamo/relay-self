"""Closed Studio audience: exact identities, bounded queue, common Runtime."""
import asyncio
import json
from uuid import uuid4

import pytest

from relay_v02.chat import SpeechBinding
from relay_v02.disclosure import SharedContext
from relay_v02.plugins import Ref
from relay_v02.storage import create, restore
from relay_v02.studio_body import MAX_EVENTS, MAX_PENDING, StudioViewerRegistry, StudioWorld
from test_v02_a2 import until
from test_v02_e0_broadcast import SOUL, Proxy, close, running


def uid():
    return str(uuid4())


def world():
    sid = uid()
    return StudioWorld("studio", SharedContext(sid, "0" * 64,
                       relationship_scope="private-studio:studio")), sid


def test_admitted_identity_queue_and_retirement():
    async def case():
        body, sid = world()
        session = uid()
        await body.connect(sid, session)
        await body.observe()
        a = body.admit_viewer("same", session_id=session)
        b = body.admit_viewer("same", session_id=session)
        assert a != b
        with pytest.raises(ValueError):
            body.comment("fake", "spoof")
        with pytest.raises(ValueError):
            body.submit_comment("fake", "spoof")
        with pytest.raises(ValueError):
            body.submit_comment(a, "stale", session_id=uid())
        assert body.submit_comment(a, "one") == 1
        assert body.submit_comment(b, "two") == 2
        assert body.submit_comment(a, "three") == 3
        frame = await body.observe()
        one = SpeechBinding(session, frame.speech[0])
        assert body.frames.empty()
        assert body.decline_chat(one)
        assert not body.decline_chat(one)
        two = SpeechBinding(session, (await body.observe()).speech[0])
        assert one.speech.speaker != two.speech.speaker
        ref = Ref(sid, session, uid(), uid())
        assert (await body.send_chat(two, "reply", ref, expression="happy")).status == "SENT"
        assert body.sent[-1].expression == "happy"
        three = SpeechBinding(session, (await body.observe()).speech[0])
        assert one.speech.speaker == three.speech.speaker
        assert one.speech.speaker not in str(body.studio_status())
        assert body.decline_chat(three)
        with pytest.raises(ValueError):
            body.submit_comment(a, "false reaction", response_to=ref.request_id, reaction="POSITIVE")
        body.submit_comment(b, "valid reaction", response_to=ref.request_id, reaction="POSITIVE")
        reaction = SpeechBinding(session, (await body.observe()).speech[0])
        assert reaction.speech.reaction == "POSITIVE"
        assert body.stop_studio(session)
        assert not body.studio_status()["accepting"]
        assert (await body.send_chat(reaction, "stale", Ref(sid, session, uid(), uid()))).status == "REJECTED"
        with pytest.raises(ValueError):
            body.submit_comment(b, "after STOP")
        assert [c["status"] for c in body.studio_status()["comments"]] == [
            "DECLINED", "SENT", "DECLINED", "CLOSED"
        ]
        await body.close()
        new_session = uid()
        other = StudioWorld("studio", body.disclosure, registry=body.registry)
        await other.connect(sid, new_session)
        await other.observe()
        with pytest.raises(ValueError):
            other.submit_comment(b, "old output", response_to=ref.request_id)
        other.submit_comment(b, "return")
        assert (await other.observe()).speech[0].speaker == two.speech.speaker
        await other.close()
    asyncio.run(case())


def test_queue_bound_revocation_and_stale_output():
    async def case():
        body, sid = world()
        session = uid()
        await body.connect(sid, session)
        await body.observe()
        a = body.admit_viewer("same")
        b = body.admit_viewer("same")
        for n in range(MAX_PENDING):
            body.submit_comment(a if n == 0 else b, str(n))
        with pytest.raises(ValueError):
            body.submit_comment(b, "overflow")
        first = SpeechBinding(session, (await body.observe()).speech[0])
        assert body.revoke_viewer(a)
        assert (await body.send_chat(first, "revoked", Ref(sid, session, uid(), uid()))).status == "REJECTED"
        with pytest.raises(ValueError):
            body.submit_comment(a, "revoked")
        for n in range(1, MAX_PENDING):
            binding = SpeechBinding(session, (await body.observe()).speech[0])
            assert binding.speech.text == str(n)
            assert body.decline_chat(binding)
        # Keep active head while other queued viewers are repeatedly revoked.
        body.submit_comment(b, "active")
        current = SpeechBinding(session, (await body.observe()).speech[0])
        for _ in range(MAX_EVENTS * 2):
            transient = body.admit_viewer("short")
            body.submit_comment(transient, "short")
            body.revoke_viewer(transient)
        status = body.studio_status()
        assert len(status["comments"]) == MAX_EVENTS
        assert any(row["text"] == "active" for row in status["comments"])
        assert body.decline_chat(current)
        await body.close()
    asyncio.run(case())


def test_registry_is_scoped_and_same_name_is_not_identity():
    body, sid = world()
    with pytest.raises(ValueError):
        StudioWorld("other", SharedContext(sid, "0" * 64), registry=body.registry)
    with pytest.raises(ValueError):
        StudioWorld("studio", SharedContext(uid(), "0" * 64), registry=body.registry)
    with pytest.raises(ValueError):
        StudioWorld("studio", SharedContext(sid, "0" * 64),
                    registry=StudioViewerRegistry(sid, "other"))


def test_runtime_studio_queued_comments_relationship_and_defer(tmp_path):
    async def case():
        root = tmp_path / "self"
        sid = create(root, SOUL, ["PRIVATE_UNDERSTANDING"])
        original = restore(root)
        grant = SharedContext(sid, original.soul.version, relationship_scope="private-studio:studio")
        body = StudioWorld("studio", grant)
        backend = Proxy()
        stop, task, session = await running(root, body, backend)
        try:
            a = body.admit_viewer("same")
            b = body.admit_viewer("same")
            body.submit_comment(a, "first?")
            body.submit_comment(b, "other?")
            body.submit_comment(a, "return?")
            await until(lambda: len(body.sent) == 3)
            assert len(backend.replies) == 3
            first, other, again = [json.loads(r.prompt) for r in backend.replies]
            assert "relationship" not in first and "relationship" not in other
            assert again["relationship"]["observed_contacts"] == 1
            assert "PRIVATE_UNDERSTANDING" not in str([first, other, again])
            backend.defer = True
            body.submit_comment(a, "skip")
            body.submit_comment(b, "also skip")
            await until(lambda: all(row["status"] == "DECLINED"
                                    for row in body.studio_status()["comments"][-2:]))
            assert len(body.sent) == 3
        finally:
            await close(stop, task)
    asyncio.run(case())

def test_no_progress_offer_expires_and_does_not_block_later_comment():
    async def case():
        sid, session = uid(), uid()
        body = StudioWorld("expiry", SharedContext(sid, "0" * 64), offer_seconds=.15)
        await body.connect(sid, session)
        await body.observe()
        try:
            viewer = body.admit_viewer("one")
            body.submit_comment(viewer, "held")
            old = SpeechBinding(session, (await body.observe()).speech[0])
            body.submit_comment(viewer, "next")
            await until(lambda: body.studio_status()["comments"][0]["status"] == "EXPIRED")
            fresh = SpeechBinding(session, (await body.observe()).speech[0])
            assert fresh.speech.text == "next"
            assert (await body.send_chat(old, "stale", Ref(sid, session, uid(), uid()))).status == "REJECTED"
            assert (await body.send_chat(fresh, "current", Ref(sid, session, uid(), uid()))).status == "SENT"
            # Revoked/expired frames waiting in the queue must not re-enter cognition.
            body.submit_comment(viewer, "unobserved")
            body.submit_comment(viewer, "last")
            await until(lambda: body.studio_status()["comments"][-2]["status"] == "EXPIRED")
            assert (await body.observe()).speech[0].text == "last"
            body.stop_studio(session)
        finally:
            await body.close()
        assert not body._offer_tasks
    asyncio.run(case())
