"""SC12 observed survival pressure; no invented body meter, NPC or skill dispatch."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer import v02_live
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEntityFact, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from relay_v02 import survival
from relay_v02.decision import Capability, Schema
from relay_v02.perception import DamageEvent, Frame, Perception, State
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from relay_v02.survival import (
    HUNGER_GOAL,
    RECOVERY_GOAL,
    REST_GOAL,
    SLEEP_GOAL,
    THREAT_GOAL,
)
from relay_v02.think import NeedTargetType
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_move import CONFIG, ScriptedChild


@pytest.fixture
def known():
    p = Perception("self", "session")
    cap = Capability(p, SimpleNamespace(classify=lambda name: NeedTargetType.FOOD,
                             classified=lambda category: ("bread", "apple") if category == "Food" else ()))
    schema = cap.exploration = Schema(cap.replace)
    p.subscribe(schema.rules, schema.observe)
    p.subscribe_frames(schema.observe_surroundings)

    def accept(at=0, damage=None, transition=None, extra=(), **facts):
        frame = Frame(
            p.self_id, p.session_id, p.sequence + 1, at,
            tuple(State(kind, value) for kind, value in facts.items()) + extra,
            body_change=transition, damage=damage,
        )
        assert p.receive(frame)
        return frame

    return cap, schema, accept


def test_hunger_and_recovery_require_actual_normalized_meters(known):
    cap, _, observe = known
    observe(BodyHunger=12, BodyHealth=16)
    assert cap.goals[HUNGER_GOAL].strength == 0.4
    assert cap.goals[RECOVERY_GOAL].strength == 0.2
    observe(BodyHunger=None, BodyHealth=None)
    assert set(cap.goals) == {HUNGER_GOAL, RECOVERY_GOAL}
    observe(BodyHunger=19, BodyHealth=20)
    assert cap.goals[HUNGER_GOAL].strength == 0.05 and RECOVERY_GOAL not in cap.goals
    observe(BodyHunger=20)
    assert not cap.goals


def test_damage_without_known_attacker_is_a_nonbinding_threat(known):
    cap, _, observe = known
    cap.operations = frozenset({"ATTACK"})
    observe(BodyHealth=20, Threat=0)
    hit = observe(damage=DamageEvent())
    original = cap.goals[THREAT_GOAL]
    assert original.sequence == hit.sequence
    assert "ダメージ" in original.description
    assert not cap.selection_goals() and not tuple(cap.candidates())
    observe(Threat=None)
    assert cap.goals[THREAT_GOAL] is original
    observe(Threat=0)
    assert THREAT_GOAL not in cap.goals

    motion = observe(Threat=1, HostileEntity=7, HostileSeenSince=3, HostileInReach=1,
                     HandReady=1, NearbyReady=1)
    assert motion.sequence >= 3
    (bound,) = cap.candidates()
    assert bound.skill.target == "7:3"
    observe(Threat=None, HostileEntity=None, HostileSeenSince=None, HostileInReach=None)
    assert THREAT_GOAL in cap.goals and not tuple(cap.candidates())


def test_positive_activity_not_clock_wounds_standing_or_unknown(known):
    cap, schema, observe = known
    posture = dict(BodyHealth=20, Resting=0)
    bed = dict(Sleeping=0, BedX=2, BedY=64, BedZ=3, HandReady=1, NearbyReady=1)
    observe(1, **posture, **bed, BodyHunger=20, Stationary=1, Daylight=1)
    observe(2, **posture, **bed, BodyHunger=19, Stationary=1, Daylight=0)
    observe(3, **posture, **bed, BodyHunger=None, Stationary=0, Daylight=0)
    observe(4, **posture, **bed, BodyHunger=18, Stationary=0, Daylight=0)
    assert REST_GOAL not in cap.goals and SLEEP_GOAL not in cap.goals
    assert schema.fatigue.opening is None

    strained = observe(5, **posture, **bed, BodyHunger=17, Stationary=0, Daylight=0)
    assert schema.fatigue.opening == strained.sequence
    assert cap.goals[SLEEP_GOAL].strength > cap.goals[REST_GOAL].strength
    cap.operations = frozenset({"REST", "SLEEP"})
    assert not tuple(cap.candidates())  # Movement/darkness does not authorize either.
    observe(6, **posture, **bed, BodyHunger=17, Stationary=1, Daylight=0)
    assert {c.skill.skill_id for c in cap.candidates(goal_limit=None)} == {"REST", "SLEEP"}
    assert {c.skill.target for c in cap.candidates() if c.skill.skill_id == "SLEEP"} == {"bed:2:64:3"}

    prior = cap.goals[REST_GOAL]
    observe(7, **posture, **bed, BodyHunger=17, Stationary=1, Daylight=0)
    assert cap.goals[REST_GOAL] is prior
    observe(8, **posture, **bed, BodyHunger=17, Stationary=1, Daylight=None)
    assert cap.goals[REST_GOAL].strength > cap.goals[SLEEP_GOAL].strength > 0
    assert schema.fatigue.opening == strained.sequence
    observe(9, **posture, **bed, BodyHunger=17, Stationary=1, Daylight=1)
    assert REST_GOAL in cap.goals and SLEEP_GOAL not in cap.goals


@pytest.mark.parametrize("health,winner", [(16, REST_GOAL), (12, RECOVERY_GOAL)])
def test_same_rest_action_spends_one_goal_slot(known, health, winner):
    cap, _, observe = known
    cap.operations = frozenset({"REST", "EAT"})
    bread = (State("Inventory", 1, "bread"),)
    observe(1, BodyHunger=20, BodyHealth=health, Stationary=1, extra=bread)
    observe(2, BodyHunger=19, BodyHealth=health, Stationary=0, Daylight=1, extra=bread)
    observe(3, BodyHunger=19, BodyHealth=health, Stationary=1, Daylight=1, extra=bread)
    assert {HUNGER_GOAL, RECOVERY_GOAL, REST_GOAL} <= cap.goals.keys()
    assert [(c.skill.skill_id, c.goal_id) for c in cap.candidates()] == [
        ("EAT", HUNGER_GOAL), ("REST", winner),
    ]


@pytest.mark.parametrize("pose", ["rest", "sleep"])
def test_only_sustained_witnessed_safe_pause_relieves_activity(known, pose):
    cap, schema, observe = known
    values = dict(BodyHealth=20, BodyHunger=20, Daylight=0, Threat=0, NearbyReady=1)
    observe(0, **values, Stationary=1)
    values["BodyHunger"] = 19
    observe(50, **values, Stationary=0)
    assert REST_GOAL in cap.goals

    down = {"Resting": 1} if pose == "rest" else {
        "Sleeping": 1, "BedX": 2, "BedY": 64, "BedZ": 3,
    }
    up = {"Resting": 0} if pose == "rest" else {"Sleeping": 0}
    observe(100, **values, **down, Stationary=1)
    assert schema.fatigue.opening is not None
    observe(200, **values, **up, Stationary=1)  # Starting + quick interrupt isn't relief.
    assert schema.fatigue.opening is not None
    observe(300, **values, **down, Stationary=1)
    observe(400, **(values | {"Threat": None}), **up, Stationary=1)
    uncovered = {k: v for k, v in values.items() if k not in ("Threat", "NearbyReady")}
    observe(450, **uncovered, **down, Stationary=1)
    observe(1400, **uncovered, **up, Stationary=1)  # Omission isn't a calm/covered interval.
    assert schema.fatigue.opening is not None
    observe(1500, **values, **down, Stationary=1)
    observe(2550, **values, **up, Stationary=1)
    assert REST_GOAL not in cap.goals and schema.fatigue.opening is None
    assert HUNGER_GOAL in cap.goals  # No hunger/health recovery was invented.


def test_body_transition_clears_volatile_activity_and_unscoped_danger(known):
    cap, schema, observe = known
    observe(1, BodyHunger=20, BodyHealth=20, Stationary=1)
    observe(2, BodyHunger=19, BodyHealth=20, Stationary=0)
    observe(3, damage=DamageEvent())
    observe(4, transition="DIED", BodyHealth=0)
    assert REST_GOAL not in cap.goals and THREAT_GOAL not in cap.goals
    observe(5, transition="RESTORED", BodyHealth=20, BodyHunger=5, Stationary=0)
    assert schema.fatigue.opening is None and REST_GOAL not in cap.goals


def test_new_observed_strain_drives_existing_native_rest_twice(tmp_path, monkeypatch):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
    monkeypatch.setattr(v02_live, "_REST_PAUSE_SECONDS", 0.12)
    monkeypatch.setattr(survival, "_REST_SAMPLE_MS", 50)

    async def exercise():
        child = ScriptedChild(journal)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = v02_live.LiveBody(CONFIG, journal=journal, operations=frozenset({"REST"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            assert not events(session, "RUN_STARTED")
            for count in (1, 2):
                child.x += 1
                child.food -= 1
                child.emit("move")
                child.emit("health")  # same actual pose after movement, now stationary
                await until(lambda: len(events(session, "RUN_ENDED")) >= count)
                results = events(session, "RUN_ENDED")
                event = results[-1]
                assert event["goal_id"] == REST_GOAL
                assert event["reason"] == "RESTED_NO_RECOVERY"
                assert event["before"]["health"] == event["after"]["health"] == 20
                assert "fatigue_opening" in event["before"] and "fatigue_opening" not in event["after"]
                assert REST_GOAL not in session.execution.capability.goals
                assert len(results) == count
            assert not child.sent and len(child.readers) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(exercise())


class HostileChild(ScriptedChild):
    distance = 4.5
    present = True
    uncertain = False

    async def receive(self):
        row = await super().receive()
        if not self.present or not isinstance(row, MineflayerObservation):
            return row
        snap = row.snapshot
        name, kind = ("unknown", "other") if self.uncertain else ("skeleton", "hostile")
        mob = MineflayerEntityFact(9, name, kind, self.distance, replace(snap.position, x=snap.position.x+self.distance))
        return replace(
            row, snapshot=replace(
                snap, nearby_entities=(mob,),
                nearby_entities_coverage=replace(snap.nearby_entities_coverage, candidate_count=1),
            ),
        )


def test_out_of_reach_hostile_interrupts_rest_but_cannot_bind_attack(tmp_path, monkeypatch):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
    monkeypatch.setattr(v02_live, "_REST_PAUSE_SECONDS", 0.15)

    async def exercise():
        child = HostileChild(journal)
        child.health = 12
        child.emit("health")
        child.emit("health")

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = v02_live.LiveBody(CONFIG, journal=journal, operations=frozenset({"REST", "ATTACK"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            p = session.perception
            cap = session.execution.capability
            await until(lambda: p.get("Stationary").state.value == 1)
            assert p.get("Threat").state.value == 1
            assert p.get("HostileEntity").state.value is None
            assert p.get("HostileInReach").state.value == 0
            assert THREAT_GOAL in cap.goals and not tuple(cap.candidates())
            assert not events(session, "RUN_STARTED")
            child.uncertain = True
            child.emit("entities")
            await until(lambda: p.get("Threat").state.value is None)
            assert THREAT_GOAL in cap.goals and not tuple(cap.candidates())
            child.uncertain = False
            child.present = False
            child.emit("entities")
            await until(lambda: p.get("Resting").state.value == 1)
            assert THREAT_GOAL not in cap.goals
            child.present = True
            child.emit("entities")
            await until(lambda: events(session, "RUN_ENDED"))
            (rest,) = events(session, "RUN_ENDED")
            assert rest["skill_id"] == "REST" and rest["reason"] == "REST_INTERRUPTED"
            assert not child.sent and not body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(exercise())



def test_reachable_non_zombie_hostile_uses_the_same_current_native_binding(tmp_path, monkeypatch):
    from test_v02_choice_restoration import Backend

    async def exercise():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
        child = HostileChild(journal)
        child.distance = 2.5

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = v02_live.LiveBody(CONFIG, journal=journal, operations=frozenset({"ATTACK"}))
        stop, worker, session = await started(root, Backend("DEFER"), body)
        try:
            p = session.perception
            await until(lambda: p.get("HostileEntity").state.value == 9)
            born = p.get("HostileSeenSince").state.value
            assert p.get("HostileInReach").state.value == 1
            assert p.body_frame.attack_offers == (("skeleton", f"9:{born}"),)
            assert body.channel.attack_mobs[9] == ("skeleton", "hostile", born)
            assert not child.sent
            child.distance = 4.5
            child.emit("entities")
            await until(lambda: p.get("HostileEntity").state.value is None)
            assert p.get("Threat").state.value == 1 and p.get("HostileInReach").state.value == 0
            assert not p.body_frame.attack_offers and not child.sent
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(exercise())
