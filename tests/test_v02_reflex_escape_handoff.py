"""Actual Runtime priority handoff: one selected escape, separate effect owners."""
import asyncio
from dataclasses import replace
from time import time_ns

import pytest

from relay_v02.perception import DamageEvent, Frame
from relay_v02.plugins import FrontierMoveReceipt, Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_escape_automatic import Pursuit
from test_v02_hunt_automatic import OneSelection


class CooperativePursuit(Pursuit):
    def __init__(self, interrupted_distance, release):
        super().__init__("continuous")
        self.interrupted_distance = interrupted_distance
        self.release = release
        self.current = None
        self.started = asyncio.Event()
        self.interrupt = asyncio.Event()
        self.finish = asyncio.Event()
        self.interrupts = []
        self.reflexes = []
        self.cancelled = 0
        self.order = []

    def confirmed_available(self, operation, self_id, session_id):
        return (self.identity == (self_id, session_id) and operation in self.handlers
                and self.current is None and not self.physical_authority_held)

    def interrupt_move(self, ref):
        if self.current != ref:
            return False
        self.interrupts.append(ref)
        self.interrupt.set()
        return True

    def hit(self):
        self.sequence += 1
        self.frames.put_nowait(Frame(*self.identity, self.sequence, time_ns() // 1_000_000, (),
                                     damage=DamageEvent(self.skeleton.entity_id, self.skeleton.born_seq)))
        return self.sequence

    async def operate_retreat(self, target, ref, still_current):
        assert self.current is None
        if self.operations:
            self.order.append("RESUMED_MOVE")
            assert self.reflexes
            return await super().operate_retreat(target, ref, still_current)
        assert still_current()
        self.operations.append(("MOVE", target))
        self.current = ref
        self.order.append("OLD_STARTED")
        self.started.set()
        try:
            await self.finish.wait() if self.release == "gaining" else await self.interrupt.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            self.physical_authority_held = True
            raise
        finally:
            self.current = None
        if self.release == "hold":
            self.physical_authority_held = True
            self.order.append("HOLD")
            return Receipt(ref, None, "HOLD")
        self.x -= self.interrupted_distance
        self.walk = self.source = None
        if self.release == "gaining":
            self.x = -16
            self.clear = True
            self.arrival = target, (float(self.x), 64., 0.)
        seq = self.publish(probe=f"{ref.request_id}:part:0:next")
        await self.session.perception.wait_through(seq)
        self.arrival = None
        self.new_lane()
        self.source = self.sequence + 1
        self.order.append("OLD_RELEASED")
        self.publish()
        if self.release == "gaining":
            return FrontierMoveReceipt(ref, seq, "DESTINATION_ARRIVED", target,
                                       self.native_session, outcome="SUCCESS", segments=1,
                                       forward=16., horizontal_distance=16.)
        if self.release == "unknown":
            return FrontierMoveReceipt(ref, seq, "DESTINATION_UNCONFIRMED", target,
                                       self.native_session, outcome="UNKNOWN", segments=1,
                                       forward=float(self.interrupted_distance),
                                       horizontal_distance=float(self.interrupted_distance),
                                       pose_confirmed=False, cause="POSE_UNCONFIRMED", control_released=True)
        return FrontierMoveReceipt(ref, seq, "DESTINATION_INTERRUPTED", target,
                                   self.native_session, outcome="FAILED", segments=1,
                                   forward=float(self.interrupted_distance),
                                   horizontal_distance=float(self.interrupted_distance))

    async def operate_reflex_retreat(self, direction, ref, still_current):
        # An attempted new writer before independent old release is a test failure.
        assert self.current is None and not self.physical_authority_held
        assert ref not in self.interrupts
        assert still_current()
        self.order.append("REFLEX")
        self.reflexes.append(ref)
        # This fixture deliberately supplies no new physical pulse/arrival.
        # A locally refused reflex must not erase the established escape goal.
        self.new_lane()
        self.source = self.sequence + 1
        await self.session.perception.wait_through(self.publish())
        return Receipt(ref, None, "STALE_TARGET")


@pytest.mark.parametrize("distance,release", [
    (0, "settled"), (6, "settled"), (5, "unknown"), (1, "hold"), (1, "gaining"),
])
def test_same_escape_parent_after_priority_handoff(tmp_path, distance, release):
    async def scenario():
        body = CooperativePursuit(distance, release)
        model = OneSelection(choose="MOVE")
        root = tmp_path / "self"
        create(root, "危険から離れたい。", [])
        stop, worker, session = await started(root, model, body, explore_regions=False)
        body.session = session
        try:
            await asyncio.wait_for(body.started.wait(), 2)
            if release == "gaining":
                body.skeleton = replace(body.skeleton, relative_position=(15., 0., 0.))
                await session.perception.wait_through(body.publish())
            await session.perception.wait_through(body.hit())
            if release == "gaining":
                body.finish.set()
            await until(lambda: any("automatic_escape_scope" in r for r in events(session, "RUN_ENDED")))
            rows = events(session, "RUN_ENDED")
            parents = [r for r in rows if "automatic_escape_scope" in r]
            assert len(parents) == 1
            parent = parents[0]
            children = [r for r in rows if r.get("parent_run_id") == parent["run_id"]]
            assert body.cancelled == 0
            if release == "gaining":
                assert body.order == ["OLD_STARTED", "OLD_RELEASED"]
                assert not body.interrupts and not body.reflexes
                assert parent["reason"] == "AUTOMATIC_ESCAPE_CLEAR"
            elif release == "hold":
                assert len(body.interrupts) == 1 and not body.reflexes
                assert len(children) == 1 and parent["reason"] == "HOLD"
            else:
                assert body.order == ["OLD_STARTED", "OLD_RELEASED", "REFLEX", "RESUMED_MOVE"]
                assert len(body.interrupts) == len(body.reflexes) == 1
                assert len(children) == len(body.operations) == 2
                assert len({r["request_id"] for r in children}) == 2
                assert children[0]["reason"] == ("DESTINATION_UNCONFIRMED" if release == "unknown"
                                                  else "DESTINATION_INTERRUPTED")
                assert parent["reason"] == "AUTOMATIC_ESCAPE_CLEAR"
        finally:
            body.interrupt.set()
            body.finish.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())

@pytest.mark.parametrize("signal,projectile,known,expected", [
    ("INCOMING_MOTION", False, True, True),
    ("INCOMING_MOTION", False, False, False),
    ("INCOMING_OBJECT", True, False, True),
])
def test_actual_runtime_uses_observed_incoming_before_damage(tmp_path, signal, projectile, known, expected):
    from relay_v02.perception import AttackCue
    from test_v02_reflex_cue_runtime import DirectionalCueBody
    from test_v02_reflex_evasion import AlwaysDefer

    async def scenario():
        body = DirectionalCueBody()
        body.source = replace(body.source, relative_position=(0., 0., 6.), danger_hint=known,
                              projectile=projectile, kind="arrow" if projectile else "fixture")
        root = tmp_path / "self"
        create(root, "危険から離れたい。", [])
        stop, worker, session = await started(root, AlwaysDefer(), body)
        try:
            await session.perception.wait_through(body.publish())
            body.sequence += 1
            frame = Frame(*body.identity, body.sequence, time_ns() // 1_000_000, (),
                          attack_cue=AttackCue(body.source.entity_id, body.source.born_seq,
                                               toward_self=True, signal=signal))
            body.frames.put_nowait(frame)
            await session.perception.wait_through(frame.sequence)
            if expected:
                await until(lambda: session.reflex.running is None and len(body.calls) == 1)
                assert body.calls[0][0] == "EVADE_INTENT"
            else:
                await session.perception.wait_through(body.publish())
                await asyncio.sleep(0)
                assert not body.calls
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_released_pause_is_not_the_next_reflex_token(tmp_path):
    """Deterministically inspect the done-callback/resume scheduling gap."""
    from relay_v02.execution import ReflexPause, Run
    from relay_v02.plugins import Ref
    from test_v02_reflex_cue_runtime import DirectionalCueBody
    from test_v02_reflex_evasion import AlwaysDefer

    async def scenario():
        body = DirectionalCueBody()
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), body)
        execution = session.execution
        parent_ref = Ref(*body.identity, "parent", "parent-request")
        old = Ref(*body.identity, "old", "old-request")
        new = Ref(*body.identity, "new", "new-request")
        run = Run(parent_ref, {"operation": "MOVE", "automatic_escape_scope": True},
                  action_started=True, reflex_pause=ReflexPause(old), reflex_paused=True)
        execution.runs[parent_ref.run_id] = run
        try:
            assert execution.reflex_block_reason("MOVE", old) is None
            assert execution.reflex_block_reason("MOVE", new) is not None
            execution.finish_reflex_pause(new)
            assert not run.reflex_pause.resume.is_set()
            execution.finish_reflex_pause(old)
            # The parent coroutine hasn't run its finally yet. Neither the
            # completed owner nor an unrelated cue may borrow the old slot.
            assert run.reflex_paused and run.reflex_pause.resume.is_set()
            assert execution.reflex_block_reason("MOVE", old) is not None
            assert not await execution.preempt_for_reflex("MOVE", new)
            assert run.reflex_pause.ref == old
            assert not body.calls
        finally:
            execution.runs.pop(parent_ref.run_id)
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
