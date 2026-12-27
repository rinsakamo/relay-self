"""Prior subject appraisal must never become a current target or material fact."""
import json
from dataclasses import replace

from relay_v02.memory import memory
from test_v02_dream_experience_memory import SCOPE, event


def subject_event(**kwargs):
    row = event(target="subject:12345:56789", **kwargs)
    row["payload"]["subject_appraisal"] = dict(
        subject="12345:56789", kind="salmon", current="OBSERVED",
        motion="HIGHER", motion_basis="OBSERVED_DISPLACEMENT", closing="RECEDING",
        danger="NO_DANGER_INDICATION", difficulty="APPROACH_DIFFICULT",
        coordinates=[1, 2, 3], observed_net_hp_loss=17, current_hp=19,
    )
    return row


def test_subject_appraisal_retrieval_and_dream_roundtrip(tmp_path):
    sample = subject_event(outcome="FAILED", reason="DESTINATION_BLOCKED")
    with memory(tmp_path, "self", seed={}) as db:
        db._store(sample, SCOPE)
        db.commit()
    with memory(tmp_path, "self") as db:
        recent = db.recent_experience(SCOPE, "view", [(SCOPE.session_id, sample["event_id"])])[0]
        retrieved = db.retrieve(SCOPE, "view")[0]
        past = db.retrieve_historical(replace(SCOPE, session_id="current"), "view")[0]
        dream = db.dream_candidates("current", 0)[0]
        assert recent == retrieved
        memo = recent.view()["subject_appraisal"]
        assert memo == past.view()["subject_appraisal"] == dict(dream.facts)
        assert memo["subject_kind"] == "salmon"
        assert memo["prior_motion"] == "HIGHER"
        assert memo["prior_motion_basis"] == "OBSERVED_DISPLACEMENT_NOT_MAX_CAPACITY"
        assert memo["appraisal_status"] == "PAST_CONDITIONS_CURRENT_UNVERIFIED"
        assert memo["prior_difficulty"] == "APPROACH_DIFFICULT"
        assert past.view()["scope_relationship"] == "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"
        for projection in (recent, past, dream):
            data = json.dumps(projection.view())
            assert all(private not in data for private in ("12345:56789", "coordinates", "current_hp", "observed_net_hp_loss"))
        assert db.review_dream_experiences((dream,), "current", 0)


def test_subject_appraisal_only_correlated_physical_terminal(tmp_path):
    stale = subject_event(outcome=None, reason="ROUTE_UNCONFIRMED")
    unknown = subject_event(outcome="UNKNOWN", reason="DESTINATION_BLOCKED")
    wrong_birth = subject_event()
    wrong_birth["payload"]["subject_appraisal"]["subject"] = "12345:1"
    disappeared = subject_event()
    disappeared["payload"]["subject_appraisal"]["current"] = "UNKNOWN"
    invalid_motion = subject_event()
    invalid_motion["payload"]["subject_appraisal"]["motion_basis"] = "UNSUPPORTED"
    with memory(tmp_path, "self", seed={}) as db:
        for row in (stale, unknown, wrong_birth, disappeared, invalid_motion):
            db._store(row, SCOPE)
        refs = [(SCOPE.session_id, row["event_id"]) for row in (stale, unknown, wrong_birth, disappeared)]
        found = db.recent_experience(SCOPE, "view", refs)
        assert len(found) == 2
        assert all("subject_appraisal" not in x.view() for x in found)
        projection = db.recent_experience(SCOPE, "view", [(SCOPE.session_id, invalid_motion["event_id"])])[0]
        assert "prior_motion" not in projection.view()["subject_appraisal"]
        assert "prior_motion_basis" not in projection.view()["subject_appraisal"]
