"""85 deliberately synthetic hits over 10 body lifetimes, actual Runtime mock I/O."""
import asyncio
import json
from collections import Counter
from dataclasses import replace
from time import time_ns

from relay_v02 import dev_trace
from relay_v02.perception import DamageEvent, Frame, State
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from relay_v02.walk import WalkView
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_reflex_evasion import AlwaysDefer, DamageBody


class MatrixBody(DamageBody):
    def __init__(self):
        super().__init__()
        self.scope = 1
        self.moving = False
        self.old_walk = False
        self.accepted = []

    def publish(self, restored=False):
        self.sequence += 1
        step = (WalkView("forward", origin_xz=(0., 0.), direction_xz=(0., -1.),
                         retreat_clearance=True) if self.old_walk and not restored else None)
        states = (State("BodyHealth", 20), State("BodyHunger", 20), State("PositionX", 0),
                  State("PositionY", 64), State("PositionZ", 0), State("HandReady", 1),
                  State("NearbyReady", 1), State("Stationary", int(not self.moving)),
                  State("BodyInWater", 0), State("BodySubmerged", 0), State("BodyOxygen", 20))
        if step:
            states += (State("StepTarget", self.sequence), State("StepOpen", 1), State("AtStep", 0))
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states, walk=step,
            body_change="RESTORED" if restored else None, nearby_subjects=(self.source,),
            nearby_subjects_complete=True, nearby_subjects_range=16, subject_origin=(0., 64., 0.),
            subject_scope=("minecraft:overworld", self.scope)))
        return self.sequence

    async def operate_reflex_retreat(self, direction, ref, still_current):
        assert not self.hold and still_current()
        self.calls.append(("EVADE_INTENT", direction))
        # Deliberately no physical success claim. This mock records whether
        # Body has a local positive fixture grant for the chosen direction.
        if self.old_walk:
            self.accepted.append(ref.request_id)
        return Receipt(ref, None, "STALE_TARGET")


def test_85_damage_events_with_restored_body_and_owner_control(tmp_path, monkeypatch):
    async def scenario():
        world = MatrixBody()
        output = []
        traces = []
        original = dev_trace.emit

        def capture(event, *args, **detail):
            if event in {"reflex.stimulus", "reflex.move_denial"}:
                traces.append((event, detail.get("reason")))
            return original(event, *args, **detail)

        monkeypatch.setattr(dev_trace, "emit", capture)
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        try:
            amounts = [8, 9, 8, 9, 8, 8, 8, 8, 9, 10]
            for life, hits in enumerate(amounts):
                world.scope = life + 1
                world.old_walk = life in {0, 1, 5, 7}
                world.moving = life in {3, 4, 6, 8, 9}
                world.hold = life in {5, 8}
                if life:
                    world.sequence += 1
                    world.frames.put_nowait(Frame(
                        *world.identity, world.sequence, time_ns() // 1_000_000,
                        (State("BodyHealth", 0),), body_change="DIED"))
                    await asyncio.wait_for(session.perception.wait_through(world.sequence), 2)
                world.source = replace(world.source, born_seq=world.sequence + 1)
                await asyncio.wait_for(session.perception.wait_through(world.publish(restored=bool(life))), 2)
                if life:
                    await asyncio.wait_for(session.perception.wait_through(world.publish()), 2)
                before = len(world.calls), len(world.accepted), len(traces)
                for n in range(hits):
                    # One unbound hit per life. Rest have independently
                    # witnessed source identity within that lifetime.
                    source = DamageEvent() if n == 0 else DamageEvent(7, world.source.born_seq)
                    event = world.hit(source)
                    await asyncio.wait_for(session.perception.wait_through(event.sequence), 2)
                    await asyncio.sleep(0)
                    await until(lambda: session.reflex.running is None)
                reasons = Counter(f"{event}:{reason}" for event, reason in traces[before[2]:])
                output.append(dict(life=life + 1, hits=hits, prior_walk=world.old_walk,
                                   moving=world.moving, held=world.hold,
                                   body_requests=len(world.calls) - before[0],
                                   mock_local_grants=len(world.accepted)-before[1],
                                   dispositions=dict(reasons)))
            print(json.dumps({"hits": sum(amounts), "lives": output}, sort_keys=True))
            assert sum(r["hits"] for r in output) == 85
            assert all(r["body_requests"] == 0 for r in output if r["held"])
            assert sum(r["body_requests"] for r in output) <= 75
            # The new code logs a single first disposition for each
            # accepted hit, whereas the old reference has no such trace.
            if any("reflex.stimulus:SOURCE_UNBOUND" in r["dispositions"] for r in output):
                assert sum(r["body_requests"] for r in output) == 60
                assert sum(r["dispositions"].get("reflex.stimulus:SOURCE_UNBOUND", 0) for r in output) == 10
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_current_cue_rechecked_when_owner_join_finishes(tmp_path):
    async def scenario(replaced):
        from relay_v02.perception import NearbySubject
        from test_v02_reflex_cue_runtime import DirectionalCueBody

        world = DirectionalCueBody()
        root = tmp_path / ("replaced" if replaced else "away")
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        joining, release = asyncio.Event(), asyncio.Event()
        available = False

        async def preempt(_, ref):
            nonlocal available
            assert ref.self_id == world.identity[0] and ref.session_id == world.identity[1]
            joining.set()
            await release.wait()
            available = True
            return True

        try:
            await asyncio.wait_for(session.perception.wait_through(world.publish()), 2)
            session.reflex._can_respond = lambda _, ref=None: available
            session.reflex._preempt_response = preempt
            item = world.swing(toward=True)
            await asyncio.wait_for(session.perception.wait_through(item.sequence), 2)
            await asyncio.wait_for(joining.wait(), 2)
            # Leave another danger close; it cannot justify a stale original
            # animation, whether the observed source moved or was replaced.
            frame = session.perception.body_frame
            world.sequence += 1
            original = replace(world.source, relative_position=(0., 0., 10.))
            if replaced:
                original = replace(original, born_seq=world.sequence,
                                   relative_position=(0., 0., 2.))
            other = NearbySubject(8, world.sequence, "zombie", (0., 0., 3.), True)
            world.frames.put_nowait(replace(
                frame, sequence=world.sequence, observed_at=time_ns() // 1_000_000,
                nearby_subjects=(original, other)))
            await asyncio.wait_for(session.perception.wait_through(world.sequence), 2)
            release.set()
            await until(lambda: session.reflex.running is None)
            assert not world.calls
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    for replaced in (False, True):
        asyncio.run(scenario(replaced))
