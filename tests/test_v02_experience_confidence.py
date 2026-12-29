import json
from dataclasses import replace
from uuid import uuid4

from relay_v02.experience_confidence import OBSERVED_HALF_LIFE_MS, decayed_weight
from relay_v02.memory import memory
from relay_v02.subject_appraisal import SubjectAppraisal
from test_v02_dream_experience_memory import SCOPE, event
from test_v02_subject_appraisal import frame

COND = json.dumps([0, 0, ["empty"] * 4], separators=(",", ":"))
TIME = 1_000_000


def observation(*, success=False, scope=SCOPE, subject="7:1", at=TIME, route="R", outcome=None):
    sample = event(scope, target="subject:" + subject,
                   outcome=outcome or ("SUCCESS" if success else "FAILED"),
                   reason="DESTINATION_ARRIVED" if success else "DESTINATION_BLOCKED",
                   evidence={"after": 13, "pose_confirmed": True})
    sample["payload"].update(before_sequence=10, after_sequence=13, request_id=str(uuid4()),
                             subject_judgement=dict(scope=scope.key, operation="MOVE", subject=subject,
                             kind="fixture", condition=COND, route=route, observed_at=at,
                             observed_sequence=13, issued_sequence=11))
    return sample


def judgement(db, *, scope=SCOPE, subject="7:1", kind="fixture", condition=COND, at=TIME, route="R"):
    return db.subject_judgement(scope, subject, kind, condition, route, at)


def test_observed_confidence_independent_decay_opposition_restore_and_sql_cache(tmp_path):
    with memory(tmp_path, "self", seed={}) as db:
        first = observation()
        db._store(first, SCOPE)
        assert judgement(db) == ("HARDER", 2)
        db._store(first, SCOPE)
        db._store(dict(first, event_id=str(uuid4())), SCOPE)
        assert judgement(db) == ("HARDER", 2)
        db._store(observation(), SCOPE)
        assert judgement(db) == ("HARDER", 3)
        assert judgement(db, subject="8:4") == ("HARDER", 2)
        assert judgement(db, kind="other") == ("UNKNOWN", 0)
        assert judgement(db, at=TIME-1) == ("UNKNOWN", 0)
        assert judgement(db, at=TIME + 6 * OBSERVED_HALF_LIFE_MS) == ("UNKNOWN", 0)
        assert judgement(db, condition=json.dumps([1, 1, ["empty"] * 4])) == ("UNKNOWN", 0)
        assert judgement(db, scope=replace(SCOPE, level="other")) == ("UNKNOWN", 0)
        assert judgement(db, scope=replace(SCOPE, session_id="other")) == ("HARDER", 1)
        for _ in range(2):
            db._store(observation(success=True), SCOPE)
        assert judgement(db) == ("UNKNOWN", 0)
        db._store(observation(success=True), SCOPE)
        assert judgement(db) == ("EASIER", 2)
        db.commit()
    with memory(tmp_path, "self") as db:
        assert judgement(db) == ("EASIER", 2)
        queries = []
        db._db.set_trace_callback(queries.append)
        for delta in range(300):
            judgement(db, at=TIME + delta * 100)
        assert not queries
        db._db.set_trace_callback(None)
        assert judgement(db, condition="malformed") == ("UNKNOWN", 0)


def test_refusal_unknown_and_unobserved_effect_are_not_durable(tmp_path):
    with memory(tmp_path, "self", seed={}) as db:
        for bad in (observation(outcome="UNKNOWN"), observation(), observation()):
            bad["payload"]["native_evidence"]["pose_confirmed"] = False
            db._store(bad, SCOPE)
        bad = observation()
        bad["payload"]["native_evidence"]["move_stop_reason"] = "PLAN_NO_PROGRESS"
        db._store(bad, SCOPE)
        assert judgement(db) == ("UNKNOWN", 0)


def test_online_route_difficulty_ages_only_on_reobservation():
    a = SubjectAppraisal(lambda *_: False)
    a.observe(*frame(1))
    assert a.note_attempt("subject:7:1", "DESTINATION_BLOCKED", "FAILED")
    assert a.note_attempt("subject:7:1", "DESTINATION_BLOCKED", "FAILED")
    assert a.view()[0]["difficulty"] == "APPROACH_DIFFICULT"
    later, facts = frame(2)
    a.observe(replace(later, observed_at=240_000), facts)
    assert a.view()[0]["difficulty"] == "UNKNOWN"
    assert a.note_attempt("subject:7:1", "DESTINATION_BLOCKED", "FAILED")
    assert a.view()[0]["difficulty"] == "APPROACH_FAILED"
    assert decayed_weight(1, 60_000, half_life_ms=60_000) == .5


def test_calibration_includes_current_projection_of_old_difficulty():
    from relay_v02.calibration import calibration_inputs
    cases, _ = calibration_inputs()
    assert "past_approach" in cases[2][0]
