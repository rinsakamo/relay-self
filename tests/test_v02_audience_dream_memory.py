"""Audience identity, source-bound recall cues and isolated ordinary DREAM."""
import json
from uuid import uuid4

from relay_v02.calibration import viewer_claim_calibration_input
from relay_v02.dialogue_memory import DialogueClaim
from relay_v02.disclosure import SharedContext
from relay_v02.llama_think import dream_payload, reply_payload
from relay_v02.memory import memory
from relay_v02.plugins import Ref
from relay_v02.state import Continuity
from relay_v02.storage import create
from relay_v02.think import DreamInput, parse_dream, parse_reply
from test_v02_e6_dialogue_memory import contact


def uid():
    return str(uuid4())


def accepted(db, ledger, session, seq, actor, route, text, *, claim=None, grant=None):
    binding, event = contact(db, ledger, session, seq, actor, route, text)
    db._store(*db.queue.get_nowait())
    if claim:
        assert db.register_dialogue_claim(binding, claim, event, disclosure=grant)
    return binding, event


def dream_input(sid, session, row):
    return DreamInput(Ref(sid, session, uid(), uid()), 1, 2, 0, frozenset(), "{}",
                      dialogue_ref=row)


def dream_result(req, *, claim=None, cues=()):
    return parse_dream(req, json.dumps({"result": {"ref": "dialogue:1", "claim": claim,
                                                  "cues": list(cues)}}, ensure_ascii=False))


def review(db, sid, dream_session, generation, row, *, claim=None, cues=()):
    req = dream_input(sid, dream_session, row)
    parsed = dream_result(req, claim=claim, cues=cues)
    assert parsed is not None
    assert db.review_dream_dialogue(row, dream_session, generation,
                                     claim=parsed.dialogue_claim, cues=parsed.dialogue_cues)
    return parsed


def test_claim_before_speech_and_minimum_preserves_acceptance():
    req = viewer_claim_calibration_input()
    wire = reply_payload(req, model="fixture", max_tokens=256)
    props = wire["response_format"]["schema"]["anyOf"][0]["properties"]
    assert tuple(props)[:3] == ("next", "claim", "say")
    assert "BEFORE composing say" in wire["messages"][0]["content"]
    value = {"attribute": "名前", "value": "ミナ", "quote": req.binding.speech.text}
    parsed = parse_reply(req, json.dumps({"next": "END", "claim": value,
                            "say": {"kind": "OPEN", "refs": [], "speech": "よろしくね！"}}, ensure_ascii=False))
    assert parsed.dialogue_claim == DialogueClaim(**value)


def test_unclaimed_source_dream_recovery_and_cutoff(tmp_path):
    root = tmp_path / "self"
    sid = create(root, "リルム", [])
    route, a, b = "external-private", "viewer-a", "viewer-b"
    grant = SharedContext(sid, "0"*64, relationship_scope=route)
    session, dream_session = uid(), uid()
    ledger = Continuity()
    with memory(root, sid) as db:
        _, source = accepted(db, ledger, session, 1, a, route, "わたしの名前はナツだよ。")
        before = accepted(db, ledger, session, 2, a, route, "名前は覚えている？")[0]
        raw_id = f'{session}:{source["event_id"]}'
        original = db.inspect(raw_id)
        assert db.dialogue_facts(before, disclosure=grant) == ()
        row, = db.dream_dialogue_candidates(dream_session, 3)
        assert row.record_id == raw_id and row.claim is None
        req = dream_input(sid, dream_session, row)
        wire = dream_payload(req, model="fixture", max_tokens=256)
        assert not any(k in wire["response_format"]["schema"]["properties"]["result"]["properties"]
                       for k in ("changes", "evaluated_ids", "evaluated_experience_refs"))
        assert a not in str(row.view()) and route not in str(row.view())
        assert dream_result(req, claim=dict(attribute="名前", value="捏造", quote="名前は捏造。")) is None
        assert dream_result(req, cues=("偽の名前",)) is None
        claim = dict(attribute="名前", value="ナツ", quote="わたしの名前はナツだよ。")
        parsed = review(db, sid, dream_session, 3, row, claim=claim, cues=("呼び名", "以前の自己紹介"))
        assert parsed.dialogue_claim.value == "ナツ"
        assert db.inspect(raw_id) == original
        assert not db.review_dream_dialogue(row, dream_session, 3,
                                             claim=parsed.dialogue_claim, cues=parsed.dialogue_cues)
        # Actual same-route, same-speaker accepted questions after DREAM.
        qsession = uid()
        q1 = accepted(db, ledger, qsession, 1, a, route, "呼び名を覚えている？")[0]
        q2 = accepted(db, ledger, qsession, 2, b, route, "呼び名を覚えている？")[0]
        q3 = accepted(db, ledger, qsession, 3, a, "other-route", "呼び名を覚えている？")[0]
        assert [x.value for x in db.dialogue_facts(q1, disclosure=grant)] == ["ナツ"]
        assert db.dialogue_facts(q2, disclosure=grant) == ()
        assert db.dialogue_facts(q3, disclosure=grant) == ()
        assert db.dialogue_facts(q1, disclosure=SharedContext(sid, "0"*64)) == ()
        fact, = db.dialogue_facts(q1, disclosure=grant)
        assert "呼び名" not in str(fact.recent_view())
        assert fact.recent_view()["epistemic_status"] == "HEARD"
        assert fact.recent_view()["interpretation"] == "UNVERIFIED"

        # An unpublished after-save DREAM is not authority; exact recovery
        # removes the derived cue and DREAM-created claim, never raw source.
        db.commit()
    with memory(root, sid) as db:
        again, = db.dream_dialogue_candidates(uid(), 3)
        assert again.record_id == raw_id
        assert db.inspect(raw_id) == original
        assert db._db.execute("SELECT COUNT(*) FROM memory_recall_cues").fetchone()[0] == 0
        assert db._db.execute("SELECT COUNT(*) FROM records WHERE source='DialogueClaim'").fetchone()[0] == 0


def test_cues_help_abstract_same_actor_search_never_supersede_current_claim(tmp_path):
    sid = create(tmp_path / "self", "リルム", [])
    root = tmp_path / "self"
    route, actor = "private", "viewer-a"
    grant = SharedContext(sid, "0"*64, relationship_scope=route)
    session, dsession = uid(), uid()
    ledger = Continuity()
    with memory(root, sid) as db:
        _, old = accepted(db, ledger, session, 1, actor, route, "ボルダリングが趣味だよ。",
            claim=DialogueClaim("趣味", "ボルダリング", "ボルダリングが趣味だよ。"), grant=grant)
        for i, (attr, value) in enumerate((("名前", "ナツ"), ("飲み物", "紅茶"),
                ("職業", "学生"), ("休日", "日曜日")), start=2):
            text = f"{attr}は{value}。"
            accepted(db, ledger, session, i, actor, route, text,
                     claim=DialogueClaim(attr, value, text), grant=grant)
        q = accepted(db, ledger, session, 9, actor, route, "岩壁で運動する話を覚えている？")[0]
        assert db.dialogue_facts(q, disclosure=grant, limit=1)[0].attribute != "趣味"
        row, = db.dream_dialogue_candidates(dsession, 1)
        assert row.claim.value == "ボルダリング"
        review(db, sid, dsession, 1, row, cues=("岩壁で運動",))
        assert db.dialogue_facts(q, disclosure=grant, limit=1)[0].value == "ボルダリング"
        assert db.dialogue_facts(q, disclosure=grant, limit=1)[0].recent_view().get("cues") is None
        # Newer direct correction supersedes existing tags, never exposes
        # older value by alternate tag, same actor immutable history.
        accepted(db, ledger, session, 10, actor, route, "趣味は登山。",
                 claim=DialogueClaim("趣味", "登山", "趣味は登山。"), grant=grant)
        q2 = accepted(db, ledger, session, 11, actor, route, "趣味は何だっけ？")[0]
        fact = db.dialogue_facts(q2, disclosure=grant, limit=1)[0]
        assert fact.value == "登山" and fact.corrected
        assert db.inspect(f'{session}:{old["event_id"]}')["payload"] == old


def test_late_dream_old_claim_cannot_replace_new_name_and_question_cannot_be_claim(tmp_path):
    root = tmp_path / "self"
    sid = create(root, "リルム", [])
    route, actor = "private", "viewer-a"
    grant = SharedContext(sid, "0"*64, relationship_scope=route)
    session, dsession, ledger = uid(), uid(), Continuity()
    with memory(root, sid) as db:
        accepted(db, ledger, session, 1, actor, route, "昔の名前はナツ。")
        accepted(db, ledger, session, 2, actor, route, "訂正、名前はナナ。",
                 claim=DialogueClaim("名前", "ナナ", "訂正、名前はナナ。"), grant=grant)
        row, = db.dream_dialogue_candidates(dsession, 1)
        review(db, sid, dsession, 1, row, claim=dict(attribute="名前", value="ナツ", quote="昔の名前はナツ。"),
               cues=("以前の名前",))
        q = accepted(db, ledger, session, 3, actor, route, "名前はナナかな？")[0]
        fact, = db.dialogue_facts(q, disclosure=grant)
        assert fact.value == "ナナ" and fact.corrected
        corrected, = db.dream_dialogue_candidates(dsession, 1)
        assert corrected.claim.value == "ナナ"
        review(db, sid, dsession, 1, corrected, cues=("自己紹介",))
        question, = db.dream_dialogue_candidates(dsession, 1)
        assert question.text == q.speech.text
        req = dream_input(sid, dsession, question)
        assert dream_result(req, claim=dict(attribute="名前", value="ナナ", quote="名前はナナかな")) is None
        assert parse_dream(req, '{"result":{"ref":"dialogue:2","claim":null,"cues":[]}}') is None
        assert parse_dream(req, '{"result":{"ref":"dialogue:1","claim":null,"cues":[],"changes":[]}}') is None
        review(db, sid, dsession, 1, question)
        assert db.dream_dialogue_candidates(dsession, 1) == ()


def test_unauthorized_originals_never_enter_dream(tmp_path):
    root = tmp_path / "self"
    sid = create(root, "リルム", [])
    ledger, session = Continuity(), uid()
    with memory(root, sid) as db:
        ledger.record(session, "SPEECH_RESPONSE_OBSERVED", "Perception",
                      dict(target="ungranted", route="public", speech_sequence=1,
                           frame_sequence=1, response_to=uid(), text="わたしの名前は秘密。"))
        db.accept(ledger.history[-1])
        db._store(*db.queue.get_nowait())
        assert db.dream_dialogue_candidates(uid(), 1) == ()


def test_verified_viewer_account_remains_required_for_dreamed_claim(tmp_path):
    from relay_v02.channels import ActorRef, ChannelRef
    from relay_v02.chat import Speech, SpeechBinding

    root = tmp_path / "self"
    sid = create(root, "リルム", [])
    route, actor = "private", "viewer-route-id"
    grant = SharedContext(sid, "0"*64, relationship_scope=route)
    account = ActorRef("registry", "verified")
    other = ActorRef("registry", "other")
    ledger, session, ds = Continuity(), uid(), uid()
    channel = ChannelRef(route, "one", "EXTERNAL", "PRIVATE")
    with memory(root, sid) as db:
        def bound(seq, acct, text):
            binding = SpeechBinding(session, Speech(seq, text, actor, route, actor=acct),
                                    channel=channel, relationship_actor=acct.key if acct else None)
            payload = dict(target=actor, route=route, speech_sequence=seq, frame_sequence=seq,
                           relationship=True, response_to=None, reaction=None, text=text, **channel.evidence())
            if acct:
                payload["relationship_actor"] = acct.key
            ledger.record(session, "SPEECH_CONTACT_OBSERVED", "Perception", payload)
            event = ledger.history[-1]
            db.accept(event)
            db._store(*db.queue.get_nowait())
            return binding
        bound(1, account, "わたしの名前はミナ。")
        row, = db.dream_dialogue_candidates(ds, 1)
        review(db, sid, ds, 1, row, claim=dict(attribute="名前", value="ミナ", quote="わたしの名前はミナ。"),
               cues=("自己紹介",))
        for seq, acct in enumerate((account, other, None), start=2):
            result = db.dialogue_facts(bound(seq, acct, "名前は何？"), disclosure=grant)
            assert [r.value for r in result] == (["ミナ"] if acct == account else [])
