"""C3 curiosity uses public Runtime, true LiveBody, and the common CPU-simulated llama wire."""

import asyncio
import json
from dataclasses import replace
from threading import Event

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEntityFact, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.budget import CognitionBudgets, RequestBudget
from relay_v02.decision import CURIOSITY_GOAL
from relay_v02.memory import memory
from relay_v02.perception import DamageEvent, Frame, State
from relay_v02.runtime import start
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_move import CONFIG, ScriptedChild
from test_v02_c2_question import QuestionBackend
from test_v02_exploration_observation import SeenWorld


class QuestionWire(QuestionBackend):
    def __init__(self, *, defer=False, pause=None, defer_every=False, choose=None):
        super().__init__(mode="defer-first" if defer else "normal")
        self.pause = pause
        self.paused = Event()
        self.defer_every = defer_every
        self.choose = choose

    def _http(self, path, payload=None):
        if path in ("/apply-template", "/v1/chat/completions"):
            context = json.loads(payload["messages"][1]["content"])
            edge = (
                self.pause == "decision" and path == "/v1/chat/completions" and "grammar" in payload
                or self.pause == "think-prepare" and path == "/apply-template"
                and context["profile"] == "THINK_QUESTION"
                or self.pause == "think-response" and path == "/v1/chat/completions"
                and context["profile"] == "THINK_QUESTION"
            )
            if edge and not self.paused.is_set():
                self.paused.set()
                assert self.release.wait(3), "fixture was not released"
            if path == "/v1/chat/completions" and context["profile"] == "THINK_QUESTION":
                goal = context["goal"]
                if goal["goal_id"] == CURIOSITY_GOAL:
                    kind = context["observed_nearby_kind"]
                    self.result = {"result": {
                        "question": f"{kind} はどんな時にこの辺へ来る？",
                        "hypotheses": [
                            {"claim": f"{kind} は静かな所を通るかも", "prediction": "次回も観測する"}
                        ],
                    }}
        result = super()._http(path, payload)
        if path == "/v1/chat/completions" and "grammar" in payload:
            options = context["options"]
            ordinary = next(
                (label for label, c in options.items()
                 if isinstance(c, dict) and c["skill"]["skill_id"] == self.choose), None,
            )
            if ordinary is not None:
                result["choices"][0]["message"]["content"] = ordinary
            elif self.defer_every or self.choose is not None or not any(
                isinstance(c, dict) and c["skill"]["skill_id"] == "QUESTION"
                for c in options.values()
            ):
                result["choices"][0]["message"]["content"] = next(
                    label for label, option in options.items() if option == "DEFER"
                )
        return result


@pytest.fixture
def native(tmp_path, monkeypatch):
    root = tmp_path / "self"
    self_id = create(root, "周囲を観測し、地上で安全を保つ。", [])
    journal = EffectJournal.create(root / "world.sqlite3", self_id)
    config = replace(CONFIG, move="adjacent_once", life_view="v1")

    class Native(ScriptedChild):
        kind = "pig"
        truncated = False
        extra_zombie = False
        nearby_ready = True

        async def receive(self):
            row = await super().receive()
            if not isinstance(row, MineflayerObservation):
                return row
            sample = row.snapshot
            coverage = sample.nearby_entities_coverage
            count = coverage.max_entities if self.truncated else int(self.kind is not None)
            near = tuple(MineflayerEntityFact(
                42 + i, self.kind, "mob", 1, replace(sample.position, x=sample.position.x + 1),
            ) for i in range(count))
            if self.extra_zombie:
                near += (MineflayerEntityFact(
                    78, "zombie", "mob", 1, replace(sample.position, z=sample.position.z + 1),
                ),)
            cov = replace(
                coverage, candidate_count=len(near) + int(self.truncated), truncated=self.truncated,
            )
            return replace(row, snapshot=replace(
                sample, nearby_ready=self.nearby_ready,
                nearby_entities=near, nearby_entities_coverage=cov, footing=None,
            ))

    child = Native(journal)
    child.started.config = config

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    body = LiveBody(config, journal=journal, operations=frozenset({"MOVE", "REST", "EAT"}))
    return root, child, body


def option_skills(select):
    return [c["skill"]["skill_id"] for c in select["options"].values() if c != "DEFER"]


async def publish(session, child):
    child.emit("time")
    await session.perception.wait_through(child.seq)


def assert_no_body_operations(child, body):
    assert child.sent == child.probes == [] and body.journal.ready()
    with body.journal._db() as db:
        assert db.execute("SELECT count(*) FROM moves").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM effects").fetchone() == (0,)


@pytest.mark.parametrize("at_spawn", [True, False])
@pytest.mark.parametrize("truncated", [False, True])
def test_normal_select_then_bound_question_then_normal_save(native, at_spawn, truncated):
    root, child, body = native
    child.truncated = truncated
    if not at_spawn:
        child.kind = None

    async def case():
        backend = QuestionWire()
        stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()

        def active(session):
            # These are deterministic ceilings, not calibration evidence.
            session.execution.cognition.configure_budgets(CognitionBudgets(
                RequestBudget(4096, 1, 2), RequestBudget(4096, 88, 2)
            ))
            ready.set_result(session)

        worker = asyncio.create_task(start(root, backend, body, stop, active))
        session = await asyncio.wait_for(ready, 2)
        try:
            if not at_spawn:
                assert not backend.selects
                child.kind = "pig"
                await publish(session, child)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (select,) = backend.selects
            assert [a["skill"]["skill_id"] for a in select["options"].values() if a != "DEFER"] == [
                "QUESTION"
            ]
            assert list(select["options"].values())[-1] == "DEFER"
            goal = next(g for g in select["goals"] if g["goal_id"] == CURIOSITY_GOAL)
            assert goal["strength"] == 0.1 and "pig" in goal["description"]
            (wire,) = backend.requests
            context = json.loads(wire["messages"][1]["content"])
            assert context["observed_nearby_kind"] == "pig"
            assert context["goal"]["goal_id"] == CURIOSITY_GOAL
            assert wire["max_tokens"] == 88
            assert session.perception.get("StepOpen").state.value is None
            (run,) = events(session, "RUN_ENDED")
            assert (run["skill_id"], run["reason"], run["question_goal"]) == (
                "QUESTION", "QUESTION_REGISTERED", CURIOSITY_GOAL
            )
            record = session.memory.inspect(run["question_id"])
            assert record["kind"] == "QUESTION"
            assert "pig" in record["payload"]["result"]["question"]
            assert record["payload"]["observation"]["observed_nearby_kind"] == "pig"
            assert record["payload"]["observation"]["opening_sequence"] == goal["sequence"]
            assert record["payload"]["source"]["session_id"] == session.session_id
            assert record["payload"]["result"]["hypotheses"][0]["status"] == "UNTESTED"
            assert_no_body_operations(child, body)
            return run["question_id"], record
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
            assert child.process_returncode == 0

    key, record = asyncio.run(case())
    saved = restore(root)
    with memory(root, saved.self_id) as reopened:
        assert reopened.inspect(key) == record
    assert not saved.understanding.entries


def test_defer_is_choice_and_same_evidence_is_not_reoffered(native):
    root, child, body = native

    async def case():
        backend = QuestionWire(defer=True)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: session.execution.defers == 1)
            assert not events(session, "RUN_STARTED") and not backend.requests
            # Plain repeated evidence is not a new recognition opportunity after DEFER.
            for _ in range(3):
                await publish(session, child)
            assert not session.execution.pending.is_set()
            assert len(backend.selects) == 1 and not backend.requests
            child.kind = "fox"
            await publish(session, child)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert len(backend.selects) == 2 and len(backend.requests) == 1
            assert "fox" in backend.result["result"]["question"]
            assert_no_body_operations(child, body)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("pause", ["decision", "think-prepare"])
def test_broken_observation_before_generation_never_posts_or_retries(native, pause):
    root, child, body = native

    async def case():
        backend = QuestionWire(pause=pause)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(backend.paused.is_set)
            child.kind = None
            await publish(session, child)
            # A stale selection must never revive the old binding. If L1
            # had not yet acknowledged its valid live opening, renewed
            # evidence can instead offer the new binding.
            child.kind = "pig"
            await publish(session, child)
            backend.release.set()
            await until(lambda: not session.execution.recognition.locked())
            await until(lambda: not session.execution.pending.is_set())
            if pause == "decision":
                await until(lambda: len(events(session, "RUN_ENDED")) == 1)
                # Only the fresh binding posts or creates a question.
                assert len(backend.selects) == 2 and len(backend.requests) == 1
                rows = events(session, "RUN_ENDED")
                assert rows[0]["reason"] == "QUESTION_REGISTERED"
                note = session.memory.inspect(rows[0]["question_id"])["payload"]
                assert note["observation"]["opening_sequence"] > 1
                assert len(events(session, "RUN_STARTED")) == 1
            else:
                assert len(backend.selects) == 1 and not backend.requests
                assert len(events(session, "RUN_STARTED")) == 1
                assert all("question_id" not in run for run in events(session, "RUN_ENDED"))
            assert_no_body_operations(child, body)
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("kind,truncated", [(None, False), (None, True), ("zombie", False)])
def test_no_valid_calm_opening_stays_without_select(native, kind, truncated):
    root, child, body = native
    child.kind, child.truncated = kind, truncated

    async def case():
        backend = QuestionWire()
        stop, worker, session = await started(root, backend, body)
        try:
            await publish(session, child)
            await until(lambda: not session.execution.pending.is_set())
            assert session.execution.cognition.context.compile(4096) is None
            assert not backend.selects and not backend.requests
            assert not events(session, "RUN_STARTED")
            assert_no_body_operations(child, body)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_food_and_curiosity_are_presented_by_the_same_selector(native):
    root, child, body = native
    child.food = 19
    # The first snapshot was enqueued at fixture construction; start with a hungry sample.
    child.inbox.get_nowait()
    child.emit("spawn")

    async def case():
        backend = QuestionWire(defer=True)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: session.execution.defers == 1)
            (select,) = backend.selects
            assert set(select["options"]) == {"A", "B", "C"}
            assert set(option_skills(select)) == {"EAT", "QUESTION"}
            assert list(select["options"].values()).count("DEFER") == 1
            assert session.execution.capability.goals[CURIOSITY_GOAL].strength == 0.1
            assert not backend.requests
            assert_no_body_operations(child, body)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())



def test_unsampled_subject_after_dispatch_is_saved_as_history(native):
    root, child, body = native

    async def case():
        backend = QuestionWire(pause="think-response")
        stop, worker, session = await started(root, backend, body)
        try:
            await until(backend.paused.is_set)
            child.kind = None
            await publish(session, child)
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (run,) = events(session, "RUN_ENDED")
            assert len(backend.requests) == 1 and run["reason"] == "QUESTION_HISTORICAL"
            assert run["outcome"] == "SUCCESS" and not run.get("inspection_offered")
            record = session.memory.inspect(run["question_id"])
            payload = record["payload"]
            assert payload["observation"]["historical_context"] == "OBSERVATION_UNSAMPLED"
            assert payload["observation"]["observed_nearby_kind"] == "pig"
            assert payload["epistemic_status"] == "HYPOTHETICAL"
            assert payload["result"]["hypotheses"][0]["status"] == "UNTESTED"
            assert_no_body_operations(child, body)
            return run["question_id"], record
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    request_id, record = asyncio.run(case())
    saved = restore(root)
    with memory(root, saved.self_id) as reopened:
        assert reopened.inspect(request_id) == record
    assert not saved.understanding.entries


@pytest.mark.parametrize("invalidates", ["subject", "danger"])
def test_brief_loss_during_bound_question_is_not_erased_by_another_observation(native, invalidates):
    root, child, body = native

    async def case():
        backend = QuestionWire(pause="think-response")
        stop, worker, session = await started(root, backend, body)
        try:
            await until(backend.paused.is_set)
            if invalidates == "subject":
                child.kind = None
                await publish(session, child)
                child.kind = "pig"
            else:
                child.extra_zombie = True
                await publish(session, child)
                assert session.perception.get("Threat").state.value == 1
                child.extra_zombie = False
            await publish(session, child)
            assert session.perception.body_frame.observed_entity_kinds == ("pig",)
            assert session.perception.get("Threat").state.value == 0
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (run,) = events(session, "RUN_ENDED")
            if invalidates == "subject":
                assert run["reason"] == "QUESTION_HISTORICAL"
                assert session.memory.inspect(run["question_id"])["payload"]["observation"][
                    "historical_context"] == "OBSERVATION_UNSAMPLED"
                assert not run.get("inspection_offered")
            else:
                assert run["reason"] == "STALE_QUESTION"
                assert "question_id" not in run and session.memory.inspect(run["request_id"]) is None
            assert_no_body_operations(child, body)
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_independent_damage_event_revokes_question_even_if_the_next_sample_is_safe(tmp_path):
    class IndependentDamageBody(SeenWorld):
        async def observe(self):
            frame = await super().observe()
            if frame.damage is not None:
                return replace(frame, observed_entity_kinds=())
            return frame

    root = tmp_path / "self"
    create(root, "周りを確かめる。", [])
    body = IndependentDamageBody(("pig",), health=20, hunger=20, bread=0, threat=0)

    async def case():
        backend = QuestionWire(pause="think-response")
        stop, worker, session = await started(root, backend, body)
        p = session.perception
        try:
            await until(backend.paused.is_set)
            previous = p.body_frame
            body.sequence += 1
            body.frames.put_nowait(Frame(
                *body.identity, body.sequence, body.sequence * 220, (), damage=DamageEvent(),
            ))
            await asyncio.wait_for(p.wait_through(body.sequence), 2)
            assert p.body_frame is previous  # Independent event, not a replacement sample.
            await asyncio.wait_for(p.wait_through(body.publish()), 2)
            assert p.body_frame.observed_entity_kinds == ("pig",)
            assert p.get("Threat").state.value == 0
            backend.release.set()
            await until(lambda: any(r["skill_id"] == "QUESTION" for r in events(session, "RUN_ENDED")))
            (run,) = [r for r in events(session, "RUN_ENDED") if r["skill_id"] == "QUESTION"]
            assert run["reason"] == "STALE_QUESTION"
            assert "question_id" not in run and session.memory.inspect(run["request_id"]) is None
            assert all(r["operation"] == "THINK" for r in events(session, "RUN_STARTED"))
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_novel_observation_updates_the_ordinary_choice_only_once(native):
    root, child, body = native
    child.kind, child.food = None, 19
    child.inbox.get_nowait()
    child.emit("spawn")

    async def case():
        backend = QuestionWire(defer_every=True)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: session.execution.defers == 1)
            child.kind = "pig"
            await publish(session, child)
            await until(lambda: session.execution.defers == 2)
            without, with_interest = backend.selects
            assert option_skills(without) == ["EAT"]
            assert set(option_skills(with_interest)) == {"EAT", "QUESTION"}
            await publish(session, child)
            assert not session.execution.pending.is_set()
            assert len(backend.selects) == 2 and not backend.requests
            assert_no_body_operations(child, body)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())



@pytest.mark.parametrize("skill", ["EAT", "REST"])
@pytest.mark.parametrize("pause", ["decision", "think-prepare"])
def test_unrelated_new_goal_does_not_revoke_the_selected_question(tmp_path, skill, pause):
    root = tmp_path / "self"
    create(root, "周りを観測する。", [])
    body = SeenWorld(("pig",), health=20, hunger=20, bread=1)

    class OpportunityWire(QuestionWire):
        def _http(self, path, payload=None):
            result = super()._http(path, payload)
            if path == "/v1/chat/completions" and "grammar" in payload:
                context = json.loads(payload["messages"][1]["content"])
                ordinary = next(
                    (label for label, choice in context["options"].items()
                     if choice != "DEFER" and choice["skill"]["skill_id"] == skill), None,
                )
                if ordinary is not None:
                    result["choices"][0]["message"]["content"] = ordinary
            return result

    async def case():
        backend = OpportunityWire(pause=pause)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(backend.paused.is_set)
            # Complete the later ordinary need in one mock action. In the old fixture it
            # was deferred, so Q and the ordinary DECISION could legitimately race to
            # leave two or three SELECT posts even though only one question was asked.
            if skill == "EAT":
                body.hunger = 19
            else:
                body.health = 19
            seq = body.publish()
            await session.perception.wait_through(seq)
            assert {c.skill.skill_id for c in session.execution.capability.candidates()} == {
                skill, "QUESTION",
            }
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            await until(lambda: (
                not session.execution.pending.is_set()
                and not session.execution.recognition.locked()
                and not session.execution.runs
            ))
            assert len(backend.selects) == 2 and len(backend.requests) == 1
            first, second = map(option_skills, backend.selects)
            assert first == ["QUESTION"] and second == [skill]
            runs = {r["skill_id"]: r for r in events(session, "RUN_ENDED")}
            question, resolved = runs["QUESTION"], runs[skill]
            assert question["reason"] == "QUESTION_REGISTERED"
            assert session.memory.inspect(question["question_id"])["kind"] == "QUESTION"
            assert resolved["outcome"] == "SUCCESS" and resolved["reason"] == "OBSERVED"
            assert body.hunger == body.health == 20
            assert session.execution.cognition.context.compile(4096) is None
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("skill", ["EAT", "REST"])
def test_normal_selected_skill_still_runs_when_question_coexists(tmp_path, skill):
    root = tmp_path / "self"
    create(root, "まず体を大切にする。", [])
    world = SeenWorld(
        ("pig",), health=12 if skill == "REST" else 20,
        hunger=12 if skill == "EAT" else 20, bread=1,
    )

    async def case():
        backend = QuestionWire(choose=skill)
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert set(option_skills(backend.selects[0])) == {"QUESTION", skill}
            (run,) = events(session, "RUN_ENDED")
            assert run["skill_id"] == skill and run["outcome"] == "SUCCESS"
            assert not backend.requests
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_two_stronger_goals_use_the_unmodified_top_k(tmp_path):
    root = tmp_path / "self"
    create(root, "まず体を大切にする。", [])
    world = SeenWorld(("pig",), health=12, hunger=12, bread=1)

    async def case():
        backend = QuestionWire(defer_every=True)
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: session.execution.defers == 1)
            assert option_skills(backend.selects[0]) == ["EAT", "REST"]
            assert len(backend.selects[0]["options"]) == 3  # Both normal plus DEFER; no extra slot.
            assert session.execution.capability.goals[CURIOSITY_GOAL].strength < 0.4
            assert not backend.requests
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_question_and_defer_share_the_normal_select_character_ceiling(tmp_path):
    root = tmp_path / "self"
    create(root, "まず体を大切にする。", [])
    world = SeenWorld(("pig",), health=20, hunger=20, bread=1)

    async def case():
        backend = QuestionWire(defer_every=True)
        stop, worker, session = await started(root, backend, world)
        try:
            context = session.execution.cognition.context
            prompt, options, _ = context.compile(4096)
            assert option_skills(json.loads(prompt)) == ["QUESTION"]
            assert options["B"] is None
            assert context.compile(len(prompt)) is not None
            compact, bound, _ = context.compile(len(prompt) - 1)
            assert option_skills(json.loads(compact)) == ["QUESTION"]
            assert "question_depth" not in json.loads(compact)["options"]["A"]
            assert bound == options
            assert context.compile(len(compact) - 1) is None
            await until(lambda: session.execution.defers == 1)
            assert len(backend.selects) == 1 and not backend.requests
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())



@pytest.mark.parametrize("pause", ["decision", "think-prepare"])
def test_known_threat_revokes_pending_question_even_if_subject_is_still_current(native, pause):
    root, child, body = native
    child.kind = "zombie"  # Already known this session, and no QUESTION in danger.

    async def case():
        backend = QuestionWire(pause=pause)
        stop, worker, session = await started(root, backend, body)
        try:
            assert session.perception.get("Threat").state.value == 1
            child.kind = "pig"
            await publish(session, child)
            await until(backend.paused.is_set)
            goal = session.execution.capability.goals[CURIOSITY_GOAL]
            child.extra_zombie = True
            await publish(session, child)
            assert session.perception.get("Threat").state.value == 1
            assert session.execution.capability.goals[CURIOSITY_GOAL] is goal
            backend.release.set()
            await until(lambda: (
                len(backend.selects) == 1 and backend._active.confirmed
                and not session.execution.recognition.locked()
                and not session.execution.pending.is_set()
            ))
            assert not backend.requests
            assert len(events(session, "RUN_STARTED")) == int(pause == "think-prepare")
            assert all("question_id" not in r for r in events(session, "RUN_ENDED"))
            assert_no_body_operations(child, body)
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize(
    "kind,health,hunger,expected,ordinary",
    [("pig", 20, 12, "EAT", ["EAT", "QUESTION"]), (None, 8, 12, "REST", ["EAT", "REST"])],
)
def test_small_select_budget_retains_the_highest_score_and_rebinds_labels(
    tmp_path, kind, health, hunger, expected, ordinary,
):
    root = tmp_path / "self"
    create(root, "まず体を大切にする。", [])
    body = SeenWorld(() if kind is None else (kind,), health=health, hunger=hunger, bread=1)

    async def case():
        backend = QuestionWire(defer_every=True)
        stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()

        def active(session):
            session.execution.cognition.configure_budgets(CognitionBudgets(
                RequestBudget(487, 1, 2), RequestBudget(4096, 88, 2)
            ))
            ready.set_result(session)

        worker = asyncio.create_task(start(root, backend, body, stop, active))
        session = await asyncio.wait_for(ready, 2)
        try:
            context = session.execution.cognition.context
            full, _, _ = context.compile(4096)
            assert option_skills(json.loads(full)) == ordinary
            result = context.compile(487)
            assert result is not None
            compact, offered, _ = result
            assert len(compact) <= 487
            assert tuple(offered) == ("A", "B") and offered["B"] is None
            assert offered["A"].skill.skill_id == expected
            await until(lambda: session.execution.defers == 1)
            (select,) = backend.selects
            assert option_skills(select) == [expected] and select["options"]["B"] == "DEFER"
            assert not backend.requests and not events(session, "RUN_STARTED")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_pick_does_not_prune_its_fixed_skill_targets_to_fit(tmp_path):
    root = tmp_path / "self"
    create(root, "まず体を大切にする。", [])
    body = SeenWorld((), health=20, hunger=12, bread=1, apple=1)

    async def case():
        backend = QuestionWire(defer_every=True)
        stop, worker, session = await started(root, backend, body)
        try:
            context = session.execution.cognition.context
            _, options, _ = context.compile(4096)
            (pick,) = tuple(c for c in options.values() if c is not None)
            assert pick.skill.skill_id == "EAT_FOOD"
            prompt, targets, _ = context.compile(4096, pick=pick)
            assert tuple(targets) == ("A", "B", "C") and targets["C"] is None
            assert {c.skill.target for c in targets.values() if c is not None} == {"apple", "bread"}
            assert context.compile(len(prompt) - 1, pick=pick) is None
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("scenario", ("recovery", "deferred", "lost"))
def test_intrinsic_opening_wakes_once_on_confirmed_danger_clear(tmp_path, scenario):
    class ThreatWorld(SeenWorld):
        def states(self):
            return tuple(
                state for state in super().states() if state.type != "Threat"
            ) + (State("Threat", self.threat),)

    root = tmp_path / "self"
    create(root, "新しいものを安全に見分ける。", [])
    initial = 0 if scenario == "deferred" else 1
    world = ThreatWorld(("pig",), health=20, hunger=20, bread=0, threat=initial)
    world.handlers.pop("BRACE")  # The test controls clearance via body observation.

    async def case():
        backend = QuestionWire(defer_every=True)
        stop, worker, session = await started(root, backend, world)

        async def show(threat, kinds=("pig",)):
            world.threat, world.kinds = threat, kinds
            await session.perception.wait_through(world.publish())
            await asyncio.sleep(0)

        try:
            if scenario == "deferred":
                await until(lambda: session.execution.defers == 1)
                await show(1)
            first = len(backend.selects)
            assert first == int(scenario == "deferred")
            await show(None, ("pig",) if scenario != "lost" else ())
            assert len(backend.selects) == first
            await show(0)
            if scenario in ("recovery", "lost"):
                await until(lambda: session.execution.defers == 1)
                assert option_skills(backend.selects[0]) == ["QUESTION"]
            for threat in (0, 0, 1, 0):
                await show(threat)
            # Lost while unsafe was never considered. A genuinely new calm
            # observation may open it exactly once, just like uninterrupted recovery.
            assert len(backend.selects) == 1
            assert not backend.requests
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_partial_positive_novelty_reopens_normal_question_without_physical_grant(native):
    root, child, body = native
    child.kind, child.nearby_ready = None, False

    async def case():
        backend = QuestionWire()
        stop, worker, session = await started(root, backend, body)
        try:
            assert not backend.selects
            assert session.perception.body_frame.nearby_subjects == ()
            assert not session.perception.body_frame.nearby_subjects_complete
            assert not session.perception.confirmed("NearbyReady")
            child.kind = "pig"
            await publish(session, child)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert option_skills(backend.selects[0]) == ["QUESTION"]
            assert events(session, "RUN_ENDED")[0]["reason"] == "QUESTION_REGISTERED"
            assert session.perception.get("Threat").state.value is None
            assert session.perception.get("NearbyCount").state.value is None
            assert not session.perception.confirmed("NearbyReady")
            assert_no_body_operations(child, body)
            # A hidden/unknown row cannot bind a physical action, but a
            # positively sampled danger remains available to ordinary Self.
            child.extra_zombie = True
            await publish(session, child)
            assert session.perception.get("Threat").state.value == 1
            assert session.perception.body_frame.nearby_subjects_complete is False
            assert session.execution.capability.threat_active()
            assert_no_body_operations(child, body)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
