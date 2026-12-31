"""Current positive approach can trigger one DIRECT evasion before a hit."""
import asyncio
from dataclasses import replace
from itertools import count
from time import time_ns

import pytest

from relay_v02.perception import Frame, State
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from relay_v02.subject_appraisal import SubjectAppraisal
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_reflex_cue_runtime import DirectionalCueBody
from test_v02_reflex_evasion import AlwaysDefer
from test_v02_subject_appraisal import frame


def test_approach_evidence_without_damage_requires_positive_danger_and_opponent_motion():
    a = SubjectAppraisal(lambda _, hint: hint)
    f, facts = frame(1, distance=6., hint=True)
    a.observe(f, facts)
    assert not a.approaching_dangers(f)
    f, facts = frame(2, distance=3., hint=True)
    update = a.observe(f, facts)
    assert update.imminent and update.danger_status == 1
    assert len(a.approaching_dangers(f, fresh=True)) == 1
    assert not a.approach_rearmed(f)
    f, facts = frame(3, distance=9., hint=True)
    a.observe(f, facts)
    assert a.approach_rearmed(f)
    assert not a.approaching_dangers(f)
    f, facts = frame(4, distance=3., hint=True, origin=(6., 0., 0.))
    a.observe(f, facts)
    # Self, not the target, caused the relative distance to decrease.
    assert not a.approaching_dangers(f)
    f, facts = frame(5, empty=True, complete=False)
    a.observe(f, facts)
    assert not a.approach_rearmed(f)
    f, facts = frame(6, empty=True, complete=True)
    a.observe(f, facts)
    assert a.approach_rearmed(f)


class ApproachBody(DirectionalCueBody):
    def __init__(self, mode):
        super().__init__(moving=mode == "moving")
        self.mode = mode
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.now = count(time_ns() // 1_000_000, 100)
        self.distance = 6.

    def publish(self, *, restored=False):
        self.sequence += 1
        self.source = replace(self.source, relative_position=(0., 0., self.distance))
        if self.mode in {"neutral", "unknown"}:
            self.source = replace(self.source, kind="fixture", danger_hint=(False if self.mode == "neutral" else None))
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, next(self.now),
            (State("BodyHealth", self.health), State("BodyHunger", 20),
             State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0),
             State("HandReady", 1), State("NearbyReady", 1), State("Stationary", int(not self.moving)),
             State("BodyInWater", 0), State("BodySubmerged", 0), State("BodyOxygen", 20)),
            body_change="RESTORED" if restored else None,
            nearby_subjects=(self.source,), nearby_subjects_complete=True, nearby_subjects_range=16,
            subject_origin=(0., 64., 0.), subject_scope=("minecraft:overworld", self.scope)))
        return self.sequence

    async def operate_reflex_retreat(self, direction, ref, still_current):
        assert still_current((0., -1.))
        assert not still_current((0., 1.))
        self.calls.append(("EVADE_INTENT", direction))
        self.entered.set()
        if self.mode == "in_flight":
            await self.release.wait()
        return Receipt(ref, None, "STALE_TARGET")


@pytest.mark.parametrize("mode", ["near", "moving", "neutral", "unknown", "far", "held", "in_flight", "handled", "restored"])
def test_approach_reflex_actual_runtime_one_episode_and_rearm(tmp_path, mode):
    async def scenario():
        world = ApproachBody(mode)
        world.distance = 12. if mode == "far" else 6.
        world.hold = mode == "held"
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        try:
            await session.perception.wait_through(world.publish())
            # Model an already admitted ordinary fight/flight intent. The
            # actual Runtime supplies this callback from its Run ownership.
            if mode == "handled":
                session.reflex._approach_handled = lambda source: source == (7, 1)
            world.distance = 9. if mode == "far" else 3.
            await session.perception.wait_through(world.publish())
            positive = mode in {"near", "moving", "in_flight", "restored"}
            if positive:
                await asyncio.wait_for(world.entered.wait(), 2)
                assert world.calls == [("EVADE_INTENT", (0., -1.))]
                if mode == "in_flight":
                    # A genuine swing while the earlier one-shot response is
                    # owned must not queue a second write or replace ownership.
                    item = world.swing(toward=True)
                    await session.perception.wait_through(item.sequence)
                    world.release.set()
                await until(lambda: session.reflex.running is None)
                started_rows = [row for row in events(session, "RUN_STARTED") if row.get("pattern_id") == "EVADE"]
                assert len(started_rows) == 1
                assert started_rows[0]["stimulus_kind"] == "APPROACHING_DANGER"
                world.distance = 2.
                for _ in range(10):
                    await session.perception.wait_through(world.publish())
                assert len(world.calls) == 1
                # Positive receding observation beyond the approach band
                # reopens a new actual closing episode without wall timers.
                if mode == "restored":
                    await session.perception.wait_through(world.died())
                    world.scope += 1
                    world.source = replace(world.source, born_seq=world.sequence + 1)
                    world.distance = 6.
                    await session.perception.wait_through(world.publish(restored=True))
                else:
                    world.distance = 10.
                    await session.perception.wait_through(world.publish())
                world.distance = 3.
                await session.perception.wait_through(world.publish())
                await until(lambda: len(world.calls) == 2 and session.reflex.running is None)
            else:
                await session.perception.wait_through(world.publish())
                await asyncio.sleep(0)
                assert not world.calls
        finally:
            world.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
