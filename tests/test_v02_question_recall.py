"""Actual Runtime uses prior questions as untested data, never current authority."""
import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

from relay_v02.memory import _question_recall_query, memory
from relay_v02.state import now
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_curiosity_question import QuestionWire
from test_v02_exploration_observation import SeenWorld


def test_runtime_saved_historical_question_recalled_only_for_same_kind(tmp_path):
    root = tmp_path / "self"
    create(root, "観察したことを慎重に再考したい。", [])

    async def run():
        body = SeenWorld(("pig",), health=20, hunger=20, bread=0, threat=0)
        backend = QuestionWire(pause="think-response")
        stop, worker, session = await started(root, backend, body)
        try:
            await until(backend.paused.is_set)
            body.kinds = ()
            await session.perception.wait_through(body.publish())
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            row = events(session, "RUN_ENDED")[0]
            assert row["reason"] == "QUESTION_HISTORICAL"
            record = session.memory.inspect(row["question_id"])
            return row["question_id"], record
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    key, old = asyncio.run(run())
    with memory(root, restore(root).self_id) as db:
        assert db.inspect(key) == old

    async def replay(kind):
        body = SeenWorld((kind,), health=20, hunger=20, bread=0, threat=0)
        backend = QuestionWire()
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            payload = backend.requests[0]
            prompt = json.loads(payload["messages"][1]["content"])
            recalled = prompt.get("retrieved_hypotheses", [])
            if kind == "pig":
                assert len(recalled) == 1
                row = recalled[0]
                assert row["claim"] == old["payload"]["result"]["hypotheses"][0]["claim"]
                assert row["status"] == "UNTESTED" and row["epistemic_status"] == "HYPOTHETICAL"
                assert row["historical_context"] == "OBSERVATION_UNSAMPLED"
                assert row["scope_relationship"] == "PAST_QUESTION_CURRENT_WORLD_BODY_UNVERIFIED"
                assert key not in json.dumps(payload)
                assert "old untested ideas" in payload["messages"][0]["content"]
                capture = os.getenv("QUESTION_RECALL_CAPTURE")
                if capture:
                    Path(capture).write_text(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                assert not recalled
            assert not prompt.get("action_options") and not prompt.get("next_goal_options")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(replay("pig"))
    asyncio.run(replay("cow"))


def fixture(self_id, kind, *, status="UNTESTED", stamp=None, old=False, invalid=False):
    key = str(uuid4())
    source = dict(skill_id="QUESTION", session_id=str(uuid4()), run_id=str(uuid4()), request_id=key)
    if not old:
        source["self_id"] = self_id
    if invalid:
        source["request_id"] = "different"
    payload = dict(
        source=source, observation=dict(opening_sequence=1, input_sequence=2, observed_nearby_kind=kind),
        epistemic_status="HYPOTHETICAL", created_at=stamp or now(),
        result=dict(question="何だろう？", hypotheses=[
            dict(claim="仮説", prediction="観測する", status=status),
        ]),
    )
    return key, "QUESTION", "curiosity", "Execution", json.dumps(payload)


def test_recall_exact_index_bounded_open_only_and_old_record_compatibility(tmp_path):
    root = tmp_path / "self"
    owner = create(root, "慎重", [])
    subject = {"observed_nearby_kind": "pig"}
    valid = fixture(owner, "pig", stamp="2020-01-01", old=True)
    mixed = fixture(owner, "pig", stamp="2021-01-01")
    payload = json.loads(mixed[-1])
    payload["result"]["hypotheses"].insert(0, dict(claim="resolved", prediction="resolved", status="SUPPORTED"))
    mixed = (*mixed[:-1], json.dumps(payload))
    with memory(root, owner) as db:
        # Separate current DB identity is not inferred from arbitrary source.
        rows = [valid, mixed, fixture("foreign", "pig"), fixture(owner, "pig", invalid=True)]
        rows += [fixture(owner, "pig", status="REFUTED") for _ in range(500)]
        rows += [fixture(owner, "cow") for _ in range(100000)]
        db._db.executemany("INSERT INTO records VALUES (?,?,?,?,?)", rows)
        db.commit()
        got = db.retrieve_questions(subject, self_id=owner)
        assert len(got) == 2 and all(r["claim"] == "仮説" for r in got)
        assert not db.retrieve_questions(subject, self_id="different")
        assert not db.retrieve_questions({"observed_nearby_kind": "unknown"}, self_id=owner)
        plan = db._db.execute("EXPLAIN QUERY PLAN " + _question_recall_query(), ("entity:pig",)).fetchall()
        assert any("SEARCH" in row[-1] and "question_topic_unresolved_recent" in row[-1] for row in plan), plan
        assert not any("SCAN" in row[-1] or "TEMP B-TREE" in row[-1] for row in plan), plan


def test_recall_only_capacity_overflow_rebuilds_without_recall(tmp_path):
    from relay_v02.decision import Context
    from relay_v02.llama_backend import CONTEXT

    class RecallOverflow(QuestionWire):
        def __init__(self):
            super().__init__()
            self.preparations = []

        def _http(self, path, payload=None):
            if path == "/apply-template":
                data = json.loads(payload["messages"][1]["content"])
                if data["profile"] == "THINK_QUESTION":
                    self.preparations.append(data)
                    if "retrieved_hypotheses" in data:
                        return {"prompt": "RECALL_TOO_LARGE"}
            if path == "/tokenize" and payload["content"] == "RECALL_TOO_LARGE":
                return {"tokens": [{"id": 0}] * CONTEXT}
            return super()._http(path, payload)

    async def run():
        root = tmp_path / "self"
        owner = create(root, "慎重", [])
        with memory(root, owner) as db:
            db._db.execute("INSERT INTO records VALUES (?,?,?,?,?)", fixture(owner, "pig"))
            db.commit()
        world = SeenWorld(("pig",), health=20, hunger=20, bread=0, threat=0)
        backend = RecallOverflow()
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert len(backend.preparations) == 2 and len(backend.requests) == 1
            first, second = backend.preparations
            assert set(first) - set(second) == {"retrieved_hypotheses", "observed_objects"}
            assert first["goal"] == second["goal"]
            assert "retrieved_hypotheses" not in json.loads(backend.requests[0]["messages"][1]["content"])
            assert "old untested ideas" not in backend.requests[0]["messages"][0]["content"]
            assert events(session, "RUN_ENDED")[0]["reason"] == "QUESTION_REGISTERED"
            # Independent character-fit boundary in the same Context: the
            # minimum rendering recognizer must never request another rebuild.
            assert not Context.think_has_optional(type("Request", (), {"prompt": json.dumps(second)})())
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_recall_is_dropped_if_character_fit_has_no_room(tmp_path):
    async def run():
        root = tmp_path / "self"
        owner = create(root, "慎重", [])
        with memory(root, owner) as db:
            db._db.execute("INSERT INTO records VALUES (?,?,?,?,?)", fixture(owner, "pig"))
            db.commit()
        world = SeenWorld(("pig",), health=20, hunger=20, bread=0, threat=0)
        backend = QuestionWire(pause="think-response")
        stop, worker, session = await started(root, backend, world)
        try:
            await until(backend.paused.is_set)
            execution = session.execution
            cap = execution.capability
            context = execution.cognition.context
            run, = execution.runs.values()
            candidate = cap.curiosity_question()
            assert candidate is not None
            _, data = context._question_data(candidate, run.question)
            limit = len(context._think_text(data))
            narrow = context.compile_question(candidate, run.ref, limit, run.question)
            assert len(narrow.prompt) == limit
            assert narrow.recalled_hypotheses == 0
            assert "retrieved_hypotheses" not in json.loads(narrow.prompt)
            assert not context.think_has_optional(narrow)
            full = context.compile_question(candidate, run.ref, 4096, run.question)
            assert full.recalled_hypotheses == 1
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
