"""Viewer knowledge stays HEARD, scoped, and sourced by accepted Perception."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from relay_v02.chat import SpeakingOpportunity, Speech, SpeechBinding
from relay_v02.dialogue_memory import DialogueClaim, DialogueFact
from relay_v02.disclosure import SharedContext
from relay_v02.memory import memory
from relay_v02.state import Continuity
from relay_v02.storage import create


def uid():
    return str(uuid4())


def contact(db, continuity, session, sequence, actor, route, text, *, accepted=True):
    binding = SpeechBinding(session, Speech(sequence, text, actor, route))
    continuity.record(session, "SPEECH_CONTACT_OBSERVED", "Perception", dict(
        target=actor, route=route, speech_sequence=sequence, frame_sequence=sequence,
        relationship=True, response_to=None, reaction=None, text=text))
    event = continuity.history[-1]
    if accepted:
        db.accept(event)
    return binding, event


def test_source_scoped_durable_correction_and_repeated_evidence(tmp_path):
    root = tmp_path / "self"
    sid = create(root, "hello", [])
    route, actor, session = "private-studio:a", "viewer-one", uid()
    disclosure = SharedContext(sid, "0"*64, relationship_scope=route)
    continuity = Continuity()

    def claim(db, seq, text, value, attribute="好きな食べ物"):
        b, event = contact(db, continuity, session, seq, actor, route, text)
        c = DialogueClaim(attribute, value, text)
        assert db.register_dialogue_claim(b, c, event, disclosure=disclosure)
        assert not db.register_dialogue_claim(b, c, event, disclosure=disclosure)
        return b

    with memory(root, sid) as db:
        first = claim(db, 1, "りんごが好き", "りんご")
        assert db.dialogue_facts(first, disclosure=disclosure) == ()
        second = claim(db, 2, "やはりりんご", "りんご")
        facts = db.dialogue_facts(second, disclosure=disclosure)
        # E16 carries the timestamp of the actual accepted source, rather than
        # only its freshness band. The exact timestamp remains source-bound.
        original_at = next(e["accepted_at"] for e in continuity.history
                           if e["payload"].get("speech_sequence") == 1)
        expected_at = datetime.fromisoformat(original_at).astimezone(UTC)
        assert datetime.fromisoformat(facts[0].accepted_at) == expected_at
        assert facts == (DialogueFact(route, actor, "好きな食べ物", "りんご", 1, "FRESH", False,
                                      "りんごが好き", facts[0].accepted_at),)
        next_b, _ = contact(db, continuity, session, 3, actor, route, "今は何が好き？")
        assert db.dialogue_facts(next_b, disclosure=disclosure)[0].confidence == 2
        claim(db, 4, "今は梨が好き", "梨")
        claim(db, 5, "梨が一番", "梨")
        claim(db, 6, "名前はリナ", "リナ", "名前")
        db.commit()
        stored = db.inspect(f"dialogue:{session}:4")
        assert stored["kind"] == "KNOWLEDGE"
        assert stored["payload"]["epistemic_status"] == "HEARD"
        assert stored["payload"]["quote"] == "今は梨が好き"
        assert stored["payload"]["event_id"] and stored["payload"]["actor"] == actor

    with memory(root, sid) as db:
        fresh = uid()
        question, _ = contact(db, continuity, fresh, 1, actor, route, "覚えてる？")
        facts = {f.attribute: f for f in db.dialogue_facts(question, disclosure=disclosure)}
        assert facts["好きな食べ物"].value == "梨" and facts["好きな食べ物"].corrected
        assert facts["好きな食べ物"].confidence == 2
        assert facts["名前"].view() == dict(attribute="名前", value="リナ", epistemic_status="HEARD",
                                           quote="名前はリナ", interpretation="UNVERIFIED",
                                           confidence=1, freshness="FRESH", corrected=False)
        assert all(f.route == route and f.speaker == actor for f in facts.values())
        assert route not in str([r.view() for r in facts.values()])
        assert actor not in str([r.view() for r in facts.values()])
        other, _ = contact(db, continuity, fresh, 2, "viewer-two", route, "覚えて？")
        foreign, _ = contact(db, continuity, fresh, 3, actor, "other-route", "覚えて？")
        assert db.dialogue_facts(other, disclosure=disclosure) == ()
        assert db.dialogue_facts(foreign, disclosure=disclosure) == ()
        assert db.dialogue_facts(question, disclosure=SharedContext(sid, "0"*64)) == ()


def test_forged_event_and_value_rejected(tmp_path):
    root = tmp_path / "self"
    sid = create(root, "hello", [])
    session, actor, route = uid(), "viewer", "private-studio:test"
    grant = SharedContext(sid, "0"*64, relationship_scope=route)
    continuity = Continuity()
    with memory(root, sid) as db:
        binding, event = contact(db, continuity, session, 1, actor, route, "名前はリナ", accepted=False)
        claim = DialogueClaim("名前", "リナ", "名前はリナ")
        assert not db.register_dialogue_claim(binding, claim, event, disclosure=grant)
        db.accept(event)
        wrong = dict(event, event_id=uid())
        assert not db.register_dialogue_claim(binding, claim, wrong, disclosure=grant)
        absent = DialogueClaim("名前", "ケン", "名前はケン")
        assert not db.register_dialogue_claim(binding, absent, event, disclosure=grant)
        with pytest.raises(ValueError):
            DialogueClaim("名前", "ケン", "名前はリナ")
        with pytest.raises(ValueError):
            DialogueClaim("a"*49, "b", "b")
        forged = SpeechBinding(session, Speech(1, "名前はケン", actor, route))
        assert not db.register_dialogue_claim(forged, absent, event, disclosure=grant)
        assert db.dialogue_facts(forged, disclosure=grant) == ()
        self_b = SpeechBinding(session, Speech(1, "名前はリナ", sid, route))
        assert not db.register_dialogue_claim(self_b, claim, event, disclosure=grant)
        floor = SpeechBinding(session, SpeakingOpportunity(1, route))
        assert not db.register_dialogue_claim(floor, claim, event, disclosure=grant)
        assert not db.register_dialogue_claim(binding, claim, event, disclosure=SharedContext(sid,"0"*64))
        assert db.register_dialogue_claim(binding, claim, event, disclosure=grant)
        assert not db.register_dialogue_claim(binding, DialogueClaim("別の属性", "リナ", "名前はリナ"),
                                              event, disclosure=grant)


def test_age_decay_and_bounded_lookup(tmp_path, monkeypatch):
    from relay_v02 import memory as memory_module

    root = tmp_path / "self"
    sid = create(root, "hello", [])
    session, actor, route = uid(), "viewer", "private-studio:test"
    grant = SharedContext(sid, "0"*64, relationship_scope=route)
    continuity = Continuity()
    with memory(root, sid) as db:
        for n in range(6):
            b, e = contact(db, continuity, session, n, actor, route, f"値{n}")
            assert db.register_dialogue_claim(b, DialogueClaim(f"属性{n}", f"値{n}", f"値{n}"), e,
                                              disclosure=grant)
        q, _ = contact(db, continuity, session, 7, actor, route, "問い")
        future = datetime.now(UTC) + timedelta(days=150)
        monkeypatch.setattr(memory_module, "now", lambda: future.isoformat())
        facts = db.dialogue_facts(q, disclosure=grant)
        assert len(facts) == 4 and all(f.confidence == 0 and f.freshness == "STALE" for f in facts)
        assert len(db.dialogue_facts(q, disclosure=grant, limit=1)) == 1
        assert db.dialogue_facts(q, disclosure=grant, limit=5) == ()


def test_speech_sent_stored_only_as_unindexed_experience(tmp_path):
    root = tmp_path / "self"
    sid = create(root, "hello", [])
    with memory(root, sid) as db:
        continuity = Continuity()
        continuity.subscribe(db.accept)
        session = uid()
        continuity.record(session, "SPEECH_SENT", "Execution", dict(
            target="viewer", route="private", speech_sequence=1, text="reply", request_id=uid(), relationship=True))
        event = continuity.history[-1]
        assert db.queue.qsize() == 1
        db._store(*db.queue.get_nowait())
        record_id = f'{session}:{event["event_id"]}'
        assert db.inspect(record_id)["kind"] == "EXPERIENCE"
        assert not db._db.execute("SELECT id FROM experience_index WHERE id=?", (record_id,)).fetchall()

def test_canonical_time_correction_after_lower_sequence_restore_and_future_exclusion(tmp_path):
    root = tmp_path / "self"
    sid = create(root, "hello", [])
    route, actor = "private", "viewer"
    grant = SharedContext(sid, "0"*64, relationship_scope=route)
    with memory(root, sid) as db:
        def add(session, seq, accepted_at, text, value):
            history = Continuity()
            b, e = contact(db, history, session, 1, actor, route, text, accepted=False)
            e.update(sequence=seq, accepted_at=accepted_at)
            db.accept(e)
            if value:
                assert db.register_dialogue_claim(b, DialogueClaim("好き", value, text), e, disclosure=grant)
            return b
        add(uid(), 1000, "2026-12-01T08:00:00+09:00", "梨が好き", "梨")
        add(uid(), 2, "2026-12-02T00:00:00+00:00", "リンゴは嫌い", "リンゴ")
        add(uid(), 3, "2026-12-04T00:00:00+00:00", "桃が好き", "桃")
        q = add(uid(), 3, "2026-12-03T00:00:00+00:00", "覚えてる？", None)
        fact = db.dialogue_facts(q, disclosure=grant)[0]
        assert fact.value == "リンゴ" and fact.corrected
        assert fact.view()["quote"] == "リンゴは嫌い"
        assert fact.view()["interpretation"] == "UNVERIFIED"


def test_unscoped_raw_dialogue_not_added_to_memory_queue(tmp_path):
    root = tmp_path / "self"
    sid = create(root, "hello", [])
    with memory(root, sid) as db:
        ledger = Continuity()
        ledger.subscribe(db.accept)
        session = uid()
        ledger.record(session, "SPEECH_CONTACT_OBSERVED", "Perception", dict(
            target="viewer", route="private", speech_sequence=1, text="private input"))
        ledger.record(session, "SPEECH_SENT", "Execution", dict(
            target="viewer", route="private", speech_sequence=1, text="private reply"))
        assert db.queue.empty()
        ledger.record(session, "SPEECH_RESPONSE_OBSERVED", "Perception", dict(
            target="viewer", route="private", speech_sequence=1, text="legacy response"))
        assert db.queue.qsize() == 1  # unchanged legacy response experience policy
