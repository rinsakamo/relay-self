"""Three typed motives through the ordinary Runtime, with mock transport/model only."""

import asyncio
import json
from itertools import count

import pytest

from adapters.mineflayer import v02_live, v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.decision import (
    MISMATCH_GOAL,
    RESUME_GOAL,
    REVIEW_MOVE_GOAL,
    STEP_GOAL,
    THREAT_GOAL,
    Candidate,
    Capability,
    Skill,
)
from relay_v02.execution import Result
from relay_v02.memory import memory
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockWorldBody, Ref
from relay_v02.storage import create, restore
from relay_v02.walk import WalkDestination, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, events, started
from test_v02_b2_adjacent import incoming
from test_v02_b2_move import rows
from test_v02_b2_self_damage import enqueue
from test_v02_c2_question import QuestionBackend
from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK, DestinationChild, journal_runs


class PositiveWorld(MockWorldBody):
    def publish(self, block=None, position=0, level="minecraft:overworld"):
        self.sequence += 1
        objects = ObservedObjects(level, 1, (ObservedBlock(0, 64, 2, block),), ()) if block else None
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, self.sequence, (
                State("BodyHealth", 20), State("BodyHunger", 20), State("Threat", 0),
                State("PositionX", position), State("PositionY", 64), State("PositionZ", 0),
            ), observed_objects=objects,
        ))
        return self.sequence


@pytest.mark.parametrize("choice", ["think", "defer", "stale"])
def test_understanding_disagreement_uses_one_normal_question_not_a_body_target(tmp_path, choice):
    async def run():
        root = tmp_path / "self"
        create(root, "私は確認した証拠を区別する。", [])
        backend = QuestionBackend(mode={"defer": "defer-first", "stale": "hold"}.get(choice, "normal"))
        body = PositiveWorld()
        stop, worker, session = await started(root, backend, body)
        try:
            for sample, pose in [("oak_log", 0), ("oak_log", 1), (None, 1), ("chest", 1)]:
                await session.perception.wait_through(body.publish(sample, pose))
            await until(lambda: len(backend.selects) == 1)
            select = backend.selects[0]
            assert {row["goal_id"] for row in select["options"].values() if row != "DEFER"} == {
                MISMATCH_GOAL,
            }
            if choice == "defer":
                await until(lambda: session.execution.defers == 1)
                assert backend.requests == []
            else:
                if choice == "stale":
                    await until(backend.dispatched.is_set)
                    await session.perception.wait_through(body.publish(None, 1))
                    backend.release.set()
                await until(lambda: len(events(session, "RUN_ENDED")) == 1)
                end, = events(session, "RUN_ENDED")
                assert end["reason"] == ("QUESTION_REGISTERED" if choice == "think" else "STALE_QUESTION")
                request = json.loads(backend.requests[0]["messages"][1]["content"])
                assert request["goal"]["review_evidence"] == {
                    "expected": "oak_log", "observed": "chest",
                    "expected_sequence": 3, "observation_sequence": 5,
                }
                assert "observed_objects" not in request  # No physical check handles.
                assert not end.get("inspection_offered")
            for _ in range(12):
                await session.perception.wait_through(body.publish("chest", 2))
            assert len(backend.selects) == 1
            assert session.individual.understanding.revision == 0
        finally:
            stop.set()
            backend.release.set()
            await asyncio.wait_for(worker, 3)
        data = restore(root)
        assert data.understanding.export() == {"revision": 0, "entries": []}
        if choice == "think":
            with memory(root, data.self_id) as db:
                stored = db.inspect(end["question_id"])
                assert stored["payload"]["epistemic_status"] == "HYPOTHETICAL"
                assert stored["payload"]["observation"]["review_evidence"]["expected"] == "oak_log"

    asyncio.run(run())


class StaticChild(DestinationChild):
    def _anchor(self, seq):
        z = 4 if self.case == "arrival" else 5
        self.anchor = dict(seq=seq, x=0, y=64, z=z, kind="chest", source="nearby")
        self.target = f"place:{seq}:0:64:{z}"
        return self.anchor

    def offer(self, seq, *, destination=None):
        if self.anchor["kind"] == "horse":
            self._anchor(2)
        row = super().offer(seq, destination=destination)
        row["walk"]["observed"]["source"] = "nearby"
        return row

    def regrant(self, *, level=None):
        if level is not None:
            self.level = level
        self._anchor(self.seq + 1)
        self.site = self.offer(self.seq + 1)
        self.emit("move")

    def emit(self, kind, request_id=None):
        self.seq += 1
        row = incoming(self.seq, site=self.site, kind=kind, z=self.z)
        row["snapshot"]["time"]["time_of_day"] = 100 + self.tick
        row["snapshot"]["observed_objects"] = {
            "level": getattr(self, "level", "minecraft:overworld"), "epoch": 1,
            "blocks": [{"x": 0, "y": 64, "z": (4 if self.case == "arrival" else 5), "block": "chest"}],
            "drops": [],
        }
        if self.terminal_status is not None:
            row["snapshot"]["destination_status"] = self.terminal_status
            self.terminal_status = None
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), move=CONFIG_WITH_LOOK.move, look=True))


def physical(tmp_path, monkeypatch, case):
    root = tmp_path / "physical"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "危険なら様子を見直す。", []))
    child = StaticChild(journal, case)
    world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK", "REST"}))

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
    monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)
    return root, journal, child, world


@pytest.mark.parametrize("what", ["move", "defer", "stale-refusal", "different-world", "initial-defer"])
def test_threat_interrupted_static_move_only_returns_as_fresh_choice(tmp_path, monkeypatch, what):
    root, journal, child, world = physical(tmp_path, monkeypatch, "arrival")

    if what == "stale-refusal":
        from relay_v02.plugins import Receipt

        async def rejected(operation, target, ref):
            assert operation == "MOVE"
            return Receipt(ref, None, "STALE_TARGET")

        monkeypatch.setattr(world, "operate", rejected)

    async def run():
        backend = ControlledBackend()
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(backend.requests) == 1)
            p, cap = session.perception, session.execution.capability
            first_options = backend.prompts[0]["options"]
            assert first_options["A"]["skill"]["skill_id"] == "MOVE"
            assert "resume_goal" not in first_options["A"]
            first_point = first_options["A"]["skill"]["target"]
            enqueue(child, source=7)  # Unattributed damage event before dispatch.
            await p.wait_through(child.seq)
            assert THREAT_GOAL in cap.goals and p.get("Threat").state.value == 0
            backend.requests[0].reply.set_result("B" if what == "initial-defer" else "A")
            await until(lambda: session.execution.cognition.phase == "IDLE")
            assert not child.sent and not rows(journal.path)
            assert (cap.resume.pending is not None) == (what != "initial-defer")
            child.regrant(level="minecraft:the_nether" if what == "different-world" else None)
            await p.wait_through(child.seq)
            await until(lambda: len(backend.requests) == 2)
            second = backend.prompts[1]["options"]
            assert second["A"]["skill"]["target"] != first_point
            assert second["A"].get("resume_goal") == (
                RESUME_GOAL if what in ("move", "defer", "stale-refusal") else None
            )
            backend.requests[1].reply.set_result("A" if what in ("move", "stale-refusal") else "B")
            if what == "move":
                await until(lambda: bool(events(session, "RUN_ENDED")))
                selected, = events(session, "SELECTED")
                assert selected["resume_goal"] == RESUME_GOAL
                assert selected["target"] == child.target and child.sent == ["start", "stop"]
                assert journal_runs(journal.path, child) == {selected["run_id"]}
            elif what == "stale-refusal":
                await until(lambda: bool(events(session, "RUN_ENDED")))
                ended, = events(session, "RUN_ENDED")
                assert ended["reason"] == "STALE_TARGET" and ended["outcome"] is None
                assert not child.sent and not rows(journal.path)
            else:
                await until(lambda: session.execution.cognition.phase == "IDLE")
                assert not child.sent and not rows(journal.path)
            for _ in range(8):
                child.emit("move")
            await p.wait_through(child.seq)
            assert len(backend.requests) == 2
            assert (cap.resume.pending is not None) == (what in ("defer", "stale-refusal"))
        finally:
            for request in backend.requests:
                if not request.reply.done():
                    request.reply.set_result("B")
                if not request.proof.done():
                    request.proof.set_result(None)
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())


@pytest.mark.parametrize("case", ["blocked", "unknown"])
def test_two_settled_move_failures_not_two_ambiguous_outcomes_open_review(tmp_path, monkeypatch, case):
    root, journal, child, world = physical(tmp_path, monkeypatch, case)

    async def run():
        backend = QuestionBackend()
        backend.begin_imagine = None  # Isolate the new review, not unrelated landmark IDLE.
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert len(backend.requests) == 0
            first = events(session, "RUN_ENDED")[-1]
            child.regrant()
            await session.perception.wait_through(child.seq)
            await until(lambda: len(events(session, "RUN_ENDED")) == (3 if case == "blocked" else 2))
            moves = [row for row in events(session, "RUN_ENDED") if row["skill_id"] == "MOVE"]
            assert len({row["run_id"] for row in moves}) == 2
            assert all(row["native_evidence"]["segments"] == 1 for row in moves)
            assert child.sent == ["start", "stop", "start", "stop"]
            assert first["reason"] == ("DESTINATION_BLOCKED" if case == "blocked" else "DESTINATION_UNCONFIRMED")
            if case == "unknown":
                assert backend.requests == []
            else:
                report = events(session, "RUN_ENDED")[-1]
                assert report["goal_id"] == REVIEW_MOVE_GOAL and report["reason"] == "QUESTION_REGISTERED"
                request = json.loads(backend.requests[0]["messages"][1]["content"])
                assert request["goal"]["review_evidence"] == {
                    "skill": "MOVE", "failures": [
                        {"sequence": row["native_evidence"]["after"], "reason": "DESTINATION_BLOCKED"}
                        for row in moves
                    ],
                }
                assert "observed_objects" not in request
            for _ in range(12):
                child.emit("move")
            await session.perception.wait_through(child.seq)
            assert len(backend.requests) == (1 if case == "blocked" else 0)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())

def step_basis(cap, seq, direction, *, blocks=(), destination=None):
    p = cap.perception
    view = WalkView(
        "forward", destination.source if destination else None, destination.kind if destination else None,
        (0., 0.) if direction else None, direction, destination=destination,
    )
    objects = ObservedObjects("minecraft:overworld", 1, blocks, ()) if blocks else None
    assert p.receive(Frame(p.self_id, p.session_id, seq, seq, (
        State("BodyHealth", 20), State("Threat", 0), State("NearbyReady", 1), State("AtStep", 0),
        State("StepOpen", 1), State("StepTarget", seq), State("PositionX", 0),
        State("PositionY", 64), State("PositionZ", 0),
    ), walk=view, observed_objects=objects))
    return Candidate(
        Skill("MOVE", "MOVE", "StepOpen", destination.target if destination else f"step:{seq}"),
        STEP_GOAL, 0.06,
    )


def test_same_forward_control_opposite_direction_is_not_same_strategy_and_unknown_breaks_chain():
    cap = Capability(Perception("self", "session"), None)
    blocks = (ObservedBlock(0, 64, 3, "chest"),)
    n = cap.move_strategy(step_basis(cap, 2, (0., 1.), blocks=blocks))
    s = cap.move_strategy(step_basis(cap, 3, (0., -1.), blocks=blocks))
    assert n is not None and s is not None and n != s
    assert cap.move_strategy(step_basis(cap, 4, None, blocks=blocks)) is None
    review = cap.failure_review
    assert review.complete(n, 4, "first-run", True, "FAILED", "NO_OBSERVED_PROGRESS") is None
    step_basis(cap, 5, (0., 1.))  # No world witness at the terminal.
    cap.completed_move(n, Result(Ref("self", "session", "unknown-run", "req"), "UNKNOWN", "HOLD"))
    step_basis(cap, 6, (0., 1.), blocks=blocks)
    assert review.complete(n, 6, "second-run", True, "FAILED", "NO_OBSERVED_PROGRESS") is None


def test_flattened_static_column_does_not_create_a_resume_identity():
    cap = Capability(Perception("self", "session"), None)
    lower, upper = ObservedBlock(0, 64, 3, "chest"), ObservedBlock(0, 65, 3, "chest")
    place = WalkDestination(2, 0, 64, 3, "nearby", "chest")
    unique = step_basis(cap, 2, (0., 1.), blocks=(lower,), destination=place)
    assert cap.interruption_target(unique).cell == lower.key[:3]
    ambiguous = step_basis(cap, 3, (0., 1.), blocks=(upper,), destination=place)
    assert cap.interruption_target(ambiguous) is None
