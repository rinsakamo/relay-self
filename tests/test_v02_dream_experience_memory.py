"""DREAM review markers on actual scoped indexed experience, including crash recovery."""

import json
import sqlite3
from dataclasses import replace
from uuid import uuid4

import pytest

from relay_v02.memory import ExperienceScope, memory
from relay_v02.state import now

SCOPE = ExperienceScope("self", "origin", 1, "minecraft:overworld", 1)


def event(scope=SCOPE, *, skill="MOVE", outcome="SUCCESS", reason="DESTINATION_ARRIVED",
          target="frontier:55:right:16", at=None, evidence=None):
    row = dict(skill_id=skill, operation={"PICKUP":"ACQUIRE"}.get(skill,skill), outcome=outcome,
               reason=reason, target=target, native_evidence=evidence or {},
               private="must-not-project", before={"coordinate":"must-not-project"})
    return dict(session_id=scope.session_id,event_id=str(uuid4()),event_type="RUN_ENDED",
                source="Execution",accepted_at=at or now(),payload=row)


def test_dream_only_indexed_actual_outcome_prioritized_and_typed(tmp_path):
    failed=event(outcome="FAILED",reason="DESTINATION_BLOCKED",at="2026-01-01T00:00:00+00:00",
                 evidence={"frontier":"frontier:55:right:16","segments":1,"progress_blocks":3,"horizontal_blocks":4})
    craft=event(skill="CRAFT",reason="OBSERVED_CRAFT",target="oak_planks",
                evidence={"before":1,"ack":2,"after":3,"craft_quantities":[[1,0],[0,4]]})
    unknown=event(outcome="UNKNOWN",reason="DESTINATION_BLOCKED")
    unscoped=event()
    foreign=replace(SCOPE,self_id="foreign")
    with memory(tmp_path,"self",seed={}) as db:
        for item,scope in ((failed,SCOPE),(craft,SCOPE),(unknown,SCOPE),(unscoped,None),(event(foreign),foreign)):
            db._store(item,scope)
        choices=db.dream_candidates("review",4)
        assert [e.record_id for e in choices]==[f"{SCOPE.session_id}:{failed['event_id']}",f"{SCOPE.session_id}:{craft['event_id']}"]
        view=choices[0].view()
        assert view["target"]=={"kind":"frontier","direction":"right"}
        assert view["facts"]=={"segments":1,"progress_blocks":3,"horizontal_blocks":4}
        assert view["scope_relationship"]=="PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"
        assert view["observed_level"]=="minecraft:overworld"
        assert choices[1].view()["facts"]==dict(material_before=1,product_before=0,material_after=0,product_after=4)
        assert choices[1].view()["target"]==dict(material="oak_log",product="oak_planks")
        assert "must-not-project" not in json.dumps([e.view() for e in choices])
        assert "frontier:55:" not in json.dumps([e.view() for e in choices])
        assert db.review_dream_experiences(choices,"other",4) is False
        assert db.review_dream_experiences((choices[0],replace(choices[1],reason="invented")),"review",4) is False
        assert db.dream_candidates("review",4)==choices
        assert db.review_dream_experiences(choices,"review",4) is True
        assert not db.review_dream_experiences(choices,"review",4)
        assert db.dream_candidates("review",4)==()
        assert db.inspect(choices[0].record_id)["kind"]=="EXPERIENCE"
        db.commit()
    # The MEMORY mark was committed, but generation 4 is still the restored
    # JSON. Reopen the unpublished review and then make generation 5 durable.
    with memory(tmp_path,"self") as db:
        recovered=db.dream_candidates("after-crash",4)
        assert [e.record_id for e in recovered]==[e.record_id for e in choices]
        assert all(e.review_session=="after-crash" for e in recovered)
        assert not db.review_dream_experiences(choices,"after-crash",4)
        assert db.review_dream_experiences(recovered,"after-crash",4)
        db.commit()
    with memory(tmp_path,"self") as db:
        assert db.dream_candidates("after-save",5)==()


def test_dream_review_projection_requires_actual_measurements_and_scope(tmp_path):
    # Unknown/mismatched effect data may not be represented as an observed delta.
    with memory(tmp_path,"self",seed={}) as db:
        malformed=event(skill="CRAFT",reason="OBSERVED_CRAFT",target="oak_planks",
                        evidence={"before":1,"ack":2,"after":3,"craft_quantities":[[1,0],[1,9]]})
        hidden=event(target="subject:123:9",evidence={"raw_forward_blocks":10,"pose_confirmed":False})
        db._store(malformed,SCOPE)
        db._store(hidden,SCOPE)
        choices=db.dream_candidates("origin",0)
        assert len(choices)==2 and all(e.facts==() for e in choices)
        assert all(e.view()["scope_relationship"]=="EARLIER_ACTION_CURRENT_STATE_UNVERIFIED" for e in choices)
        assert all("subject:123:9" not in json.dumps(e.view()) for e in choices)
        assert not db.review_dream_experiences((choices[0],choices[0]),"origin",0)
        assert db.review_dream_experiences((choices[0],),"origin",0)
        assert db.dream_candidates("origin",0)==(choices[1],)


def test_legacy_index_additive_migration_and_bounded_large_pending_query(tmp_path):
    with memory(tmp_path,"self",seed={}) as db:
        db.commit()
    # Reproduce prior index shape while keeping existing record store untouched.
    with sqlite3.connect(tmp_path/"memory.sqlite3") as old:
        old.execute("DROP INDEX dream_pending_priority_recent")
        old.execute("DROP INDEX dream_pending_recent")
        old.execute("DROP INDEX dream_review_recovery")
        old.execute("ALTER TABLE experience_index DROP COLUMN dream_generation")
        old.execute("ALTER TABLE experience_index DROP COLUMN dream_session")
    with memory(tmp_path,"self") as db:
        columns={r[1] for r in db._db.execute("PRAGMA table_info(experience_index)")}
        assert {"dream_generation","dream_session"}<=columns
        # Dense synthetic indexed rows represent scale only; exact relevant
        # records below are separately written through the ordinary indexer.
        d=db._db
        d.executemany("INSERT INTO experience_index(id,scope,topic,at,skill,outcome,reason,session_id,event_id,dream_generation,dream_session)"
                      " VALUES (?,?,'view','2025-01-01T00:00:00+00:00','MOVE','SUCCESS','DESTINATION_ARRIVED','origin',?,1,'past')",
                      ((f"origin:bulk{i}",SCOPE.key,f"bulk{i}") for i in range(100_000)))
        values=[event(outcome="FAILED",reason="DESTINATION_BLOCKED"),event()]
        for row in values:
            db._store(row,SCOPE)
        plan=d.execute("EXPLAIN QUERY PLAN "+db._dream_query(),("self",2)).fetchall()
        assert any("SEARCH" in r[-1] and "dream_pending_priority_recent" in r[-1] for r in plan),plan
        assert not any("SCAN" in r[-1] or "TEMP B-TREE" in r[-1] for r in plan),plan
        recent_plan=d.execute("EXPLAIN QUERY PLAN "+db._dream_query(recent=True),("self",8)).fetchall()
        assert any("SEARCH" in r[-1] and "dream_pending_recent" in r[-1] for r in recent_plan),recent_plan
        assert not any("SCAN" in r[-1] or "TEMP B-TREE" in r[-1] for r in recent_plan),recent_plan
        pending=db.dream_candidates("restored",1)
        assert [r.record_id for r in pending]==[f"origin:{v['event_id']}" for v in values]


def test_bounded_oversample_and_atomic_review_mark(tmp_path):
    with memory(tmp_path,"self",seed={}) as db:
        values=[event(at="2026-01-01T00:00:00+00:00"),event(at="2026-01-02T00:00:00+00:00")]
        for row in values:
            db._store(row,SCOPE)
        invalid=event(outcome="FAILED",reason="DESTINATION_BLOCKED")
        db._store(invalid,SCOPE)
        # Missing payload does not authorize a review or mask valid rows.
        db._db.execute("DELETE FROM records WHERE id=?",(f"origin:{invalid['event_id']}",))
        pending=db.dream_candidates("review",1)
        assert [row.record_id for row in pending]==[f"origin:{row['event_id']}" for row in reversed(values)]
        target=pending[1].record_id
        db._db.execute(f"""CREATE TRIGGER fail_review BEFORE UPDATE ON experience_index
            WHEN NEW.id='{target}' AND NEW.dream_generation IS NOT NULL BEGIN SELECT RAISE(ABORT,'test'); END""")
        with pytest.raises(sqlite3.Error):
            db.review_dream_experiences(pending,"review",1)
        assert db.dream_candidates("review",1)==pending
        db._db.execute("DROP TRIGGER fail_review")
        assert db.review_dream_experiences(pending,"review",1)


def test_pickup_opaque_target_only_projects_exact_linked_observed_delta(tmp_path):
    from relay_v02.action_learning import (
        ActionExperiment,
        ActionPrediction,
        ActionProbe,
        ActionWitness,
    )
    from relay_v02.plugins import Ref
    from relay_v02.think import Hypothesis, QuestionInput, QuestionResult

    scope=(SCOPE.self_id,SCOPE.session_id,SCOPE.body_epoch,(SCOPE.level,SCOPE.native_epoch))
    with memory(tmp_path,"self",seed={}) as db:
        probe=ActionProbe("ACQUIRE","pickup:opaque","wheat",1,scope)
        prediction=ActionPrediction(0,probe,2)
        source=QuestionInput(Ref("self","origin","think","question"),"goal",1,4,"{}",action_refs=(("act:1",probe),))
        db.register_question(QuestionResult(source,"question",(Hypothesis("claim","prediction"),),action_prediction=prediction))
        ref=Ref("self","origin","run","request")
        plan=ActionExperiment("question",4,prediction)
        link=db.verify_action_experiment(plan,ref,ActionWitness(scope,5,6,8,1,3),reason="OBSERVED_PICKUP")
        first=event(skill="PICKUP",reason="OBSERVED_PICKUP",target="pickup:opaque",
                    evidence={"before":6,"ack":None,"after":8})
        first["payload"].update(run_id="run",request_id="request",hypothesis_verification=link)
        other=event(skill="PICKUP",reason="OBSERVED_PICKUP",target="pickup:otherwise",
                    evidence={"before":6,"ack":None,"after":8})
        other["payload"].update(run_id="other-run",request_id="other-request",hypothesis_verification=link)
        db._store(first,SCOPE)
        db._store(other,SCOPE)
        projected={e.record_id:e for e in db.dream_candidates("new",1)}
        actual=projected[f"origin:{first['event_id']}"].view()
        assert actual["target"]=={"item":"wheat"}
        assert actual["facts"]=={"inventory_before":1,"inventory_after":3,"observed_delta":2}
        unrelated=projected[f"origin:{other['event_id']}"].view()
        assert "target" not in unrelated and "facts" not in unrelated
