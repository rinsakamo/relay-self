"""Attack animation remains a cue; only a current danger gets a reflex intent."""
import asyncio
from dataclasses import fields, replace
from time import time_ns

import pytest

from relay_v02.perception import AttackCue, Frame, State
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_reflex_evasion import AlwaysDefer, DamageBody


class DirectionalCueBody(DamageBody):
    def __init__(self, *, moving=False, scope=1, **kw):
        super().__init__(**kw)
        self.moving = moving
        self.scope = scope
        self.step = self.grant = None
        self.qualified = False

    def publish(self, *, restored=False):
        self.sequence += 1
        states = (State("BodyHealth", self.health), State("BodyHunger", 20),
                  State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0),
                  State("HandReady", 1), State("NearbyReady", 1),
                  State("Stationary", int(not self.moving)), State("BodyInWater", 0),
                  State("BodySubmerged", 0), State("BodyOxygen", 20))
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states,
            body_change="RESTORED" if restored else None,
            nearby_subjects=(self.source,), nearby_subjects_complete=True, nearby_subjects_range=16,
            subject_origin=(0., 64., 0.), subject_scope=("minecraft:overworld", self.scope)))
        return self.sequence

    def swing(self, toward=True):
        self.sequence += 1
        kw = {"toward_self": toward} if "toward_self" in {f.name for f in fields(AttackCue)} else {}
        item = Frame(*self.identity, self.sequence, time_ns() // 1_000_000, (),
                     attack_cue=AttackCue(self.source.entity_id, self.source.born_seq, **kw))
        self.frames.put_nowait(item)
        return item

    def died(self):
        self.sequence += 1
        self.frames.put_nowait(Frame(*self.identity, self.sequence, time_ns() // 1_000_000,
                                     (State("BodyHealth", 0),), body_change="DIED"))
        return self.sequence

    async def operate_reflex_retreat(self, direction, ref, still_current):
        assert still_current()
        self.calls.append(("EVADE_INTENT", direction))
        return Receipt(ref, None, "STALE_TARGET")


@pytest.mark.parametrize("condition", ["near", "moving", "neutral", "far", "held", "restored",
                                       "away", "unknown_facing"])
def test_attack_cue_reflex_actual_runtime_without_old_grant(tmp_path, condition):
    if condition in {"away", "unknown_facing"} and "toward_self" not in {f.name for f in fields(AttackCue)}:
        pytest.skip("facing cue field not yet integrated")

    async def scenario():
        world = DirectionalCueBody(moving=condition == "moving")
        if condition == "neutral":
            world.source = replace(world.source, kind="sheep", danger_hint=False)
        elif condition == "far":
            world.source = replace(world.source, relative_position=(0., 0., 10.))
        elif condition == "held":
            world.hold = True
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        try:
            await session.perception.wait_through(world.publish())
            if condition == "restored":
                await session.perception.wait_through(world.died())
                world.scope += 1
                world.source = replace(world.source, born_seq=world.sequence + 1)
                await session.perception.wait_through(world.publish(restored=True))
                stale = Frame(*world.identity, world.sequence + 1, time_ns() // 1_000_000,
                              (), attack_cue=AttackCue(7, 1))
                with pytest.raises(ValueError, match="invalid attack cue"):
                    session.perception.receive(stale)
                assert not world.calls
            invalid = Frame(*world.identity, world.sequence + 1, time_ns() // 1_000_000,
                            (), attack_cue=AttackCue(99, world.source.born_seq))
            with pytest.raises(ValueError, match="invalid attack cue"):
                session.perception.receive(invalid)
            item = world.swing(toward=False if condition == "away" else None
                               if condition == "unknown_facing" else True)
            await session.perception.wait_through(item.sequence)
            if condition in {"near", "moving", "restored"}:
                await until(lambda: world.calls)
                await until(lambda: session.reflex.running is None)
                assert world.calls == [("EVADE_INTENT", (0., -1.))]
                assert len([row for row in events(session, "RUN_STARTED") if row.get("pattern_id") == "EVADE"]) == 1
            else:
                await session.perception.wait_through(world.publish())
                await asyncio.sleep(0)
                assert not world.calls
            assert not session.perception.receive(item)
            if condition in {"away", "unknown_facing"}:
                # The doubtful cue is not an attack verdict. A new real
                # source-bound hit independently admits the fallback.
                await session.perception.wait_through(world.hit().sequence)
                await until(lambda: len(world.calls) == 1 and session.reflex.running is None)
                assert world.calls == [("EVADE_INTENT", (0., -1.))]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
