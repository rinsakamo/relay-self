"""CC07/ME09: bounded typed retrieval through ordinary L2, without a live backend."""

import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from uuid import uuid4

from relay_v02.chat import Speech, SpeechBinding
from relay_v02.decision import MISMATCH_GOAL, Skill
from relay_v02.execution import Result
from relay_v02.memory import ExperienceScope, attributed_scope, memory
from relay_v02.plugins import Ref
from relay_v02.state import now
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c2_question import QuestionBackend
from test_v02_cognitive_motives_runtime import PositiveWorld

PRIVATE = "never-project-private-reply-target-or-body"


def row(scope, *, skill="MOVE", terminal="DESTINATION_ARRIVED", outcome="SUCCESS", date=None):
    return dict(
        session_id=scope.session_id, event_id=str(uuid4()), event_type="RUN_ENDED",
        accepted_at=date or now(), source="Execution",
        payload=dict(skill_id=skill, target=PRIVATE, reason=terminal, outcome=outcome,
                     chat=PRIVATE, before={"xyz": PRIVATE}),
    )


def test_old_format_restore_index_is_bounded_and_literal(tmp_path):
    root = tmp_path / "self"
    created = create(root, "慎重", [])
    self_id = restore(root).self_id
    scope = ExperienceScope(self_id, str(uuid4()), 0, "minecraft:overworld", 1)
    with closing(sqlite3.connect(root / "memory.sqlite3")) as old:
        old.execute("DROP TABLE experience_index")
    old_record = row(scope)
    foreign_level = replace(scope, level="minecraft:nether")
    new_session = replace(scope, session_id=str(uuid4()))
    new_body = replace(scope, body_epoch=scope.body_epoch + 1)
    weakest = row(scope, date="2026-01-01T00:00:00+00:00")
    blocked = row(scope, outcome="FAILED", terminal="DESTINATION_BLOCKED", date="2026-02-01T00:00:00+00:00")
    newest = row(scope)
    with memory(root, self_id) as db:
        db._store(old_record)
        for item in (weakest, blocked, newest):
            db._store(item, scope)
        for other in (foreign_level, new_session, new_body):
            db._store(row(other), other)
        db._store(row(scope, skill="REPLY", terminal="UNKNOWN"), scope)
        db._store(row(scope, outcome="UNKNOWN", terminal="DESTINATION_BLOCKED"), scope)
        db._store(row(scope, outcome="SUCCESS", terminal="DESTINATION_BLOCKED"), scope)
        db._store(row(scope, outcome="FAILED", skill="LOOK", terminal="OBSERVED_FOCUS"), scope)
        db.commit()
    assert created == self_id
    with memory(root, self_id) as db:
        results = db.retrieve(scope, "view")
        assert [x.ref[1] for x in results] == [newest["event_id"], blocked["event_id"]]
        assert [x.ref[1] for x in db.retrieve(scope, "view", exclude_event_ids=(results[0].ref,))] == [
            blocked["event_id"], weakest["event_id"],
        ]
        assert not db.retrieve(None, "view")
        assert not db.retrieve(replace(scope, self_id=str(uuid4())), "view")
        assert not db.retrieve(replace(scope, level="not'o'rscope"), "view")
        assert not db.retrieve(scope, "food")
        assert PRIVATE not in json.dumps([x.view() for x in results])
        assert db.inspect(f"{scope.session_id}:{old_record['event_id']}")["kind"] == "EXPERIENCE"
        exclude = (f"{newest['session_id']}:{newest['event_id']}",)
        query = db._query(exclude)
        plan = db._db.execute("EXPLAIN QUERY PLAN " + query, (scope.key, "view", *exclude, 2)).fetchall()
        assert any("SEARCH" in p[-1] and "experience_scope_topic_recent" in p[-1] for p in plan), plan
        assert not any("SCAN" in p[-1] or "TEMP B-TREE" in p[-1] for p in plan), plan


def test_runtime_question_only_safe_actual_fit_references(tmp_path):
    async def case():
        root = tmp_path / "self"
        create(root, "確かなものを区別する", [])
        backend, body = QuestionBackend(), PositiveWorld()
        stop, worker, session = await started(root, backend, body)
        execution = session.execution
        cap = execution.capability
        try:
            await session.perception.wait_through(body.publish("oak_log", 0))
            scope = attributed_scope(cap.perception, cap.motive_scope())
            assert scope is not None
            older = row(scope, date="2026-01-01T00:00:00+00:00")
            db = session.memory
            db._store(older, scope)
            other_world = replace(scope, native_epoch=2)
            db._store(row(other_world, terminal="DESTINATION_BLOCKED", outcome="FAILED"), other_world)
            # Real Execution emitter: its scoped final record becomes the Recent row.
            ref = execution._ref()
            detail = execution._detail(ref, Skill("LOOK", "LOOK", "Gaze", PRIVATE), "inspect", "A")
            execution._end(ref, detail, Result(ref, "SUCCESS", "OBSERVED_FOCUS"))
            await until(lambda: len(db.retrieve(scope, "view")) == 2)
            recent = session.individual.continuity.recent()[0]
            assert "_experience_scope" not in recent["payload"]
            tight = {"a": 1}
            assert execution.cognition.context._project_l2_experience(tight, 7, "view") == ()
            assert tight == {"a": 1}
            for sample, pose in [("oak_log", 1), (None, 1), ("chest", 1)]:
                await session.perception.wait_through(body.publish(sample, pose))
            await until(lambda: any(end["skill_id"] == "QUESTION" for end in events(session, "RUN_ENDED")))
            assert len(backend.selects) == len(backend.requests) == 1
            assert "retrieved_experience" not in backend.selects[0]
            prompt = json.loads(backend.requests[0]["messages"][1]["content"])
            assert prompt["goal"]["goal_id"] == MISMATCH_GOAL
            assert prompt["recent_experience"]["reason"] == "OBSERVED_FOCUS"
            [retrieved] = prompt["retrieved_experience"]
            assert retrieved["reason"] == "DESTINATION_ARRIVED"
            assert retrieved["epistemic_status"] == "REMEMBERED"
            assert PRIVATE not in json.dumps(prompt)
            end = next(end for end in events(session, "RUN_ENDED") if end["skill_id"] == "QUESTION")
            stored = db.inspect(end["question_id"])["payload"]
            assert stored["source"]["experience_refs"] == [
                [scope.session_id, recent["event_id"]], [scope.session_id, older["event_id"]],
            ]
            chat = execution.cognition.context.compile_reply(
                SpeechBinding(scope.session_id, Speech(7, "hello", "another", "lobby")),
                Ref(scope.self_id, scope.session_id, str(uuid4()), str(uuid4())), 4096,
            )
            assert "retrieved_experience" not in json.loads(chat.prompt)
            assert "recent_experience" not in json.loads(chat.prompt)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())
