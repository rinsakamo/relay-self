"""A real pause is not failed healing: keep the strongest eligible REST motive."""

import asyncio
from types import SimpleNamespace

import pytest

from adapters.mineflayer import v02_live
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from relay_v02 import survival
from relay_v02.decision import Capability, Context, Schema
from relay_v02.perception import Frame, Perception, State
from relay_v02.state import Continuity
from relay_v02.storage import create
from relay_v02.survival import RECOVERY_GOAL, REST_GOAL
from relay_v02.think import NeedTargetType
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, events, started
from test_v02_b2_live_move import CONFIG, ScriptedChild


def fixture_context():
    p = Perception("self", "session")
    cap = Capability(p, SimpleNamespace(classify=lambda _: NeedTargetType.FOOD,
                             classified=lambda category: ("bread", "apple") if category == "Food" else ()))
    schema = cap.exploration = Schema(cap.replace)
    cap.operations = frozenset({"REST"})
    p.subscribe(schema.rules, schema.observe)
    p.subscribe_frames(schema.observe_surroundings)

    def observe(**facts):
        assert p.receive(Frame(
            p.self_id, p.session_id, p.sequence + 1, p.sequence + 1,
            tuple(State(k, v) for k, v in facts.items()),
        ))

    baseline = dict(BodyHealth=12, Stationary=1, Threat=0, NearbyReady=1,
                    Resting=0, Sleeping=0, Daylight=1)
    observe(BodyHunger=20, **baseline)
    observe(BodyHunger=19, **(baseline | {"Stationary": 0}))
    observe(BodyHunger=19, **baseline)
    current = cap.current(include_episode=True)
    assert {RECOVERY_GOAL, REST_GOAL} <= cap.goals.keys()
    return Context(SimpleNamespace(continuity=Continuity()), cap), current


def outcome(goal, current, *, outcome="SUCCESS", reason="RESTED_NO_RECOVERY",
            session_id="session"):
    return dict(session_id=session_id, payload=dict(
        goal_id=goal, skill_id="REST", target="self", before=current, after=current,
        before_sequence=3, after_sequence=4, outcome=outcome, reason=reason,
    ))


def options(context, current, *recent):
    ledger = context.state.continuity
    ledger.history = [dict(event, event_type="RUN_ENDED") for event in reversed(recent)]
    return [c.goal_id for c in context._options(current, None, ledger.recent(), ())[0].values()]


def test_rest_reason_is_screened_prior_to_dedup_and_top_k():
    context, current = fixture_context()
    cap = context.capability
    assert [c.goal_id for c in cap.candidates()] == [RECOVERY_GOAL]
    assert options(context, current) == [RECOVERY_GOAL]
    prior = outcome(RECOVERY_GOAL, current)
    assert options(context, current, prior) == [REST_GOAL]
    assert set(cap.goals) >= {RECOVERY_GOAL, REST_GOAL}
    # The latest fatigue pause without healing neither fails recovery nor
    # erases the preceding same-premise recovery attempt.
    other = outcome(REST_GOAL, current)
    assert options(context, current, other, prior) == [REST_GOAL]
    assert options(context, current, other) == [RECOVERY_GOAL]
    assert options(context, current, outcome(RECOVERY_GOAL, current, session_id="old")) == [
        RECOVERY_GOAL
    ]
    # New fatigue evidence alone isn't proof of changed healing opportunity.
    assert options(context, current | {"fatigue_opening": 80}, prior) == [REST_GOAL]
    # Mere depletion or loss of a nutrition observation is not improvement.
    for update in ({"hunger": 18}, {"hunger": None}):
        assert options(context, current | update, prior) == [REST_GOAL]
    # Relevant confirmed physiological change permits recovery again.
    for update in ({"health": 13}, {"hunger": 20}):
        assert options(context, current | update, prior) == [RECOVERY_GOAL]
    for update in ({"nearby_ready": None}, {"hunger": None}):
        assert options(context, current, outcome(RECOVERY_GOAL, current | update)) == [RECOVERY_GOAL]


def test_same_recovery_premise_outlives_unrelated_recent_prompt_entries():
    context, current = fixture_context()
    paused = outcome(RECOVERY_GOAL, current)
    unrelated = [
        dict(paused, payload=paused["payload"] | {"skill_id": skill})
        for skill in ("MOVE", "LOOK", "CRAFT", "QUESTION", "EAT")
    ]
    assert options(context, current, *unrelated, paused) == [REST_GOAL]
    assert context.state.continuity.recent()[0]["payload"]["skill_id"] == "MOVE"
    assert len(context.state.continuity.recent()) == 4
    assert options(context, current | {"hunger": 20}, *unrelated, paused) == [RECOVERY_GOAL]


@pytest.mark.parametrize("previous_goal", [RECOVERY_GOAL, REST_GOAL])
@pytest.mark.parametrize("terminal", [("FAILED", "REST_INTERRUPTED"), ("UNKNOWN", "NO_OBSERVATION")])
def test_new_successful_pause_supersedes_older_body_failure(previous_goal, terminal):
    context, current = fixture_context()
    old_failure = outcome(previous_goal, current, outcome=terminal[0], reason=terminal[1])
    assert options(context, current, old_failure) == []
    # The more recent successful pause establishes that REST is possible.
    # It doesn't imply healing or that the other purpose has disappeared.
    assert options(context, current, outcome(REST_GOAL, current), old_failure) == [RECOVERY_GOAL]
    assert options(context, current, outcome(RECOVERY_GOAL, current), old_failure) == [REST_GOAL]


@pytest.mark.parametrize("terminal", [("FAILED", "REST_INTERRUPTED"), ("UNKNOWN", "NO_OBSERVATION")])
def test_real_failed_or_uncertain_pause_still_blocks_same_premise(terminal):
    context, current = fixture_context()
    assert options(context, current, outcome(
        RECOVERY_GOAL, current, outcome=terminal[0], reason=terminal[1],
    )) == []


def test_runtime_recovery_attempt_leaves_fatigue_rest_selectable(tmp_path, monkeypatch):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
    # The first actual pause is witnessed but insufficiently sampled to attest
    # that the pre-existing fatigue episode ended. No invented physical effect.
    monkeypatch.setattr(v02_live, "_REST_PAUSE_SECONDS", 0.01)
    monkeypatch.setattr(survival, "_REST_SAMPLE_MS", 500)

    async def exercise():
        child = ScriptedChild(journal)
        child.emit("health")
        child.emit("health")  # Confirm unchanged position after spawn.

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = v02_live.LiveBody(CONFIG, journal=journal, operations=frozenset({"REST"}))
        backend = ControlledBackend()
        stop, worker, session = await started(root, backend, body)
        try:
            p = session.perception
            cap = session.execution.capability
            await until(lambda: p.get("Stationary").state.value == 1)
            assert not backend.requests
            child.x += 1
            child.food -= 1
            child.health = 12
            child.emit("move")
            child.emit("health")
            await until(lambda: len(backend.requests) == 1)

            def rest_goals(index):
                return [v["goal_id"] for v in backend.prompts[index]["options"].values()
                        if v != "DEFER" and v["skill"]["skill_id"] == "REST"]

            assert rest_goals(0) == [RECOVERY_GOAL]  # Stronger before outcome.
            assert set(cap.goals) >= {REST_GOAL, RECOVERY_GOAL}
            backend.requests[0].reply.set_result("A")
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert events(session, "RUN_ENDED")[0]["reason"] == "RESTED_NO_RECOVERY"
            assert set(cap.goals) >= {REST_GOAL, RECOVERY_GOAL}
            await until(lambda: len(backend.requests) == 2)
            assert rest_goals(1) == [REST_GOAL]  # Recovery unchanged, fatigue still a need.
            monkeypatch.setattr(v02_live, "_REST_PAUSE_SECONDS", 0.6)
            backend.requests[1].reply.set_result("A")
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            first, second = events(session, "RUN_ENDED")
            assert [e["goal_id"] for e in (first, second)] == [RECOVERY_GOAL, REST_GOAL]
            assert all(e["outcome"] == "SUCCESS" and e["reason"] == "RESTED_NO_RECOVERY"
                       and e["before"]["health"] == e["after"]["health"] == 12
                       for e in (first, second))
            assert RECOVERY_GOAL in cap.goals and REST_GOAL not in cap.goals
            await asyncio.sleep(0.02)
            assert len(backend.requests) == 2  # No same-condition recovery loop.
            child.health = 11
            child.emit("health")
            await until(lambda: len(backend.requests) == 3)
            assert rest_goals(2) == [RECOVERY_GOAL]
            backend.requests[2].reply.set_result("B")  # DEFER doesn't consume this need.
            await until(lambda: session.execution.defers == 1)
            assert RECOVERY_GOAL in cap.goals and len(events(session, "RUN_ENDED")) == 2
            assert not child.sent and not body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(exercise())
