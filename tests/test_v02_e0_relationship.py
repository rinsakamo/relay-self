"""Relationship is an optional, bounded same-viewer observation projection."""
import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from relay_v02.broadcast import MockBroadcastWorld
from relay_v02.chat import Speech, SpeechBinding
from relay_v02.disclosure import SharedContext
from relay_v02.llama_think import reply_payload
from relay_v02.memory import memory
from relay_v02.relationship import CONTACT_HALF_LIFE_MS, relationship_view
from relay_v02.storage import create, restore
from relay_v02.think import parse_reply
from test_v02_a2 import until
from test_v02_e0_broadcast import SOUL, Proxy, close, running


def test_reactions_are_observed_not_text_sentiment():
    at = datetime(2026, 1, 1, tzinfo=UTC)
    def earlier(days):
        return (at - timedelta(days=days)).isoformat()

    def row(sign, request, days=0, session="s"):
        return session, earlier(days), dict(response_to=request, reaction=sign)

    def view(*rows):
        return relationship_view(rows, route="a", speaker="u", at=at.isoformat()).view()

    first = view(row(None, None), row(None, "x"))
    assert first["observed_contacts"] == 2 and first["observed_responses"] == 1
    assert first["recent_feedback"] == "UNKNOWN" and first["feedback_confidence"] == 0
    assert first["positive_reactions"] == first["negative_reactions"] == 0
    mixed = view(row("NEGATIVE", "x"), row("POSITIVE", "y"))
    assert mixed["recent_feedback"] == "MIXED" and mixed["feedback_confidence"] == 0
    duplicate = view(row("NEGATIVE", "x"), row("POSITIVE", "x"), row("NEGATIVE", "x"))
    assert duplicate["negative_reactions"] == 1 and duplicate["positive_reactions"] == 0
    independent = view(row("NEGATIVE", "x"), row("NEGATIVE", "y"), row("NEGATIVE", "x", session="s2"))
    assert independent["feedback_confidence"] == 3
    aged = view(row("POSITIVE", "x", 8 * CONTACT_HALF_LIFE_MS / 86400000))
    assert aged["familiarity"] == 0 and aged["feedback_confidence"] == 0
    assert aged["positive_reactions"] == 1 and aged["recent_feedback"] == "UNKNOWN"
    assert view(row("NEGATIVE", "x"), row("POSITIVE", "y", 56))["recent_feedback"] == "NEGATIVE"


def test_relationship_requires_correlated_adapter_signal_and_exact_scope():
    with pytest.raises(ValueError):
        Speech(1, "いいね", "a", "b", reaction="POSITIVE")
    with pytest.raises(ValueError):
        Speech(1, "良い", "a", "b", str(uuid4()), "LOVE")
    owner = str(uuid4())
    grant = SharedContext(owner, "0" * 64, relationship_scope="mock-broadcast:other")
    with pytest.raises(ValueError):
        MockBroadcastWorld("studio", grant)


def test_scoped_relationship_runtime_reconnect_and_revocation(tmp_path):
    async def case():
        root = tmp_path / "self"
        sid = create(root, SOUL, ["PRIVATE_UNDERSTANDING"])
        old = restore(root)
        route = "mock-broadcast:studio"
        grant = SharedContext(sid, old.soul.version, relationship_scope=route)

        async def setup(world_id, disclosure):
            body, backend = MockBroadcastWorld(world_id, disclosure), Proxy()
            stop, task, session = await running(root, body, backend)
            return body, backend, stop, task, session

        async def comment(body, backend, session, text, *, viewer="same", **kwargs):
            prev = len(backend.replies)
            previous_out = len(body.sent)
            seq = body.comment(viewer, text, **kwargs)
            await session.perception.wait_through(seq)
            await until(lambda: len(backend.replies) > prev and len(body.sent) > previous_out)
            await session.memory.wait_checkpoint_prefix(session.memory.checkpoint_prefix())
            request = backend.replies[-1]
            data = json.loads(request.prompt)
            assert "relationship" not in json.dumps(backend.selects[-1])
            assert "PRIVATE_UNDERSTANDING" not in request.prompt
            return data, request, body.sent[-1]

        body, backend, stop, task, session = await setup("studio", grant)
        try:
            one, _, out1 = await comment(body, backend, session, "PRIVATE_CONTACT")
            assert "relationship" not in one
            two, _, out2 = await comment(body, backend, session, "いいね！ 大好き！", response_to=out1.ref.request_id)
            assert two["relationship"]["observed_contacts"] == 1
            assert two["relationship"]["positive_reactions"] == 0
            three, _, out3 = await comment(body, backend, session, "explicit signal", response_to=out2.ref.request_id,
                                            reaction="POSITIVE")
            assert three["relationship"]["observed_contacts"] == 2
            assert three["relationship"]["recent_feedback"] == "UNKNOWN"
            assert three["dialogue_scope"]["reaction"] == "POSITIVE"
            four, request, _ = await comment(body, backend, session, "another signal", response_to=out3.ref.request_id,
                                               reaction="NEGATIVE")
            assert four["relationship"]["positive_reactions"] == 1
            assert four["relationship"]["recent_feedback"] == "POSITIVE"
            # Same actor/session Recent can now carry the actual dialogue.
            # Relationship scores still represent witnessed ratings only.
            assert [row["viewer"] for row in four["recent_dialogue"]] == [
                "PRIVATE_CONTACT", "いいね！ 大好き！", "explicit signal"]
            assert "Relationship context" in reply_payload(request, model="mock", max_tokens=256)["messages"][0]["content"]
            with pytest.raises(ValueError):
                replace(request, shared_relationship=replace(request.shared_relationship, speaker="someone else"))
            data = json.loads(request.prompt)
            data["relationship"]["observed_contacts"] += 1
            with pytest.raises(ValueError):
                replace(request, prompt=json.dumps(data))
            result = json.dumps({"result": {"purpose": "SOCIAL", "basis": "NONE", "refs": [],
                                            "speech": "observed_contacts=3", "language": "ja"},
                                 "understanding_delta": None})
            assert parse_reply(request, result) is None
            other, _, _ = await comment(body, backend, session, "同じ名前です", viewer="different")
            assert "relationship" not in other and "recent_dialogue" not in other
            assert "PRIVATE_CONTACT" not in json.dumps(other, ensure_ascii=False)
        finally:
            await close(stop, task)
        # Explicit response records and contact metadata survive a Save Point.
        saved = restore(root)
        assert saved.soul == old.soul and saved.understanding.export() == old.understanding.export()
        assert saved.long_goals.view() == old.long_goals.view()
        contacts = [e for e in saved.continuity.history if e["event_type"] == "SPEECH_CONTACT_OBSERVED"]
        assert all("text" in e["payload"] for e in contacts)
        assert "PRIVATE_CONTACT" in {e["payload"]["text"] for e in contacts}
        with memory(root, sid) as db:
            for e in contacts:
                assert db.inspect(e["session_id"] + ":" + e["event_id"])["kind"] == "EXPERIENCE"
                assert not db.disclosed_experiences(((e["session_id"], e["event_id"]),), session_id=str(uuid4()))
        body, backend, stop, task, session = await setup("studio", grant)
        try:
            with pytest.raises(ValueError):
                body.comment("same", "old reply", response_to=out1.ref.request_id, reaction="POSITIVE")
            again, request, _ = await comment(body, backend, session, "戻ってきたよ")
            rel = again["relationship"]
            assert rel["observed_contacts"] == 4 and rel["observed_responses"] == 3
            assert rel["positive_reactions"] == rel["negative_reactions"] == 1
            assert rel["recent_feedback"] == "MIXED" and rel["feedback_confidence"] == 0
            ctx = session.execution.cognition.context
            min_input = ctx.compile_reply(request.binding, request.ref, 4000, minimum=True)
            assert "relationship" not in min_input.prompt and min_input.shared_relationship is None
            assert not min_input.recent_dialogue and not min_input.viewer_facts and not min_input.dialogue_claim_enabled
            assert "recent_dialogue" not in again and "PRIVATE_CONTACT" not in request.prompt
        finally:
            await close(stop, task)
        for world_id, disclosure in (("studio", SharedContext(sid, old.soul.version)),
                                     ("other", replace(grant, relationship_scope="mock-broadcast:other"))):
            body, backend, stop, task, session = await setup(world_id, disclosure)
            try:
                data, _, _ = await comment(body, backend, session, "戻ったのを覚えている？")
                assert "relationship" not in data
            finally:
                await close(stop, task)

    asyncio.run(case())


def test_accepted_contact_tail_merges_unwritten_and_written_without_double_counting(tmp_path):
    root = tmp_path / "self"
    sid = create(root, SOUL, [])
    state = restore(root)
    route, speaker = "mock-broadcast:studio", "mock-broadcast:studio:viewer"
    grant = SharedContext(sid, state.soul.version, relationship_scope=route)
    session_id = str(uuid4())
    response = str(uuid4())
    state.continuity.session_started(session_id)

    def record(seq, reaction, *, target=speaker, observed_route=route, scoped=True):
        state.continuity.record(session_id, "SPEECH_RESPONSE_OBSERVED", "Perception", dict(
            target=target, speech_sequence=seq, frame_sequence=seq, route=observed_route,
            response_to=response, text="private raw comment", relationship=scoped, reaction=reaction))
        return state.continuity.history[-1]

    old = record(1, "POSITIVE")
    record(2, "NEGATIVE")
    record(3, "POSITIVE", target="someone-else")
    record(4, "POSITIVE", observed_route="other")
    record(5, "POSITIVE", scoped=False)
    record(6, "POSITIVE")  # Current speech must be excluded on both paths.
    binding = SpeechBinding(session_id, Speech(6, "now", speaker, route, response, "POSITIVE"))
    with memory(root, sid) as db:
        db._store(old)  # Only the stale rating has reached the Memory writer.
        assert db.relationship(binding, disclosure=grant).feedback == "POSITIVE"
        # A later accepted negative supersedes the old rating despite write lag.
        result = db.relationship(binding, disclosure=grant, recent=state.continuity.history)
        assert result.contacts == result.responses == 2
        assert (result.positive, result.negative, result.feedback) == (0, 1, "NEGATIVE")
        db._store(state.continuity.history[2])
        assert result == db.relationship(binding, disclosure=grant, recent=state.continuity.history)
        assert db.relationship(binding, disclosure=replace(grant, relationship_scope=None),
                               recent=state.continuity.history) is None
