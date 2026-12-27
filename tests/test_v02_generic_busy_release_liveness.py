"""A slow generic WorldBody release must still become a normal SELECT opportunity."""

import asyncio
from dataclasses import replace

import pytest

from relay_v02.perception import Frame, State
from relay_v02.plugins import Receipt, SurvivalWorld
from relay_v02.storage import create
from test_v02_a2 import Trace, until
from test_v02_b1_stop import events, started


class BusyBody(SurvivalWorld):
    """Reports an explicit BodyBusy meter; no native confirmed_available method."""

    def __init__(self):
        super().__init__(health=20, hunger=12)
        self.calls = []
        self.blocked = 0

    def states(self):
        return (*super().states(), State("BodyBusy", self.blocked, "EAT"))

    async def operate(self, operation, target, ref):
        assert operation == "EAT"
        self.calls.append(operation)
        self.blocked = 1
        self.publish()
        return Receipt(ref, None, "BUSY")


@pytest.mark.parametrize("delay", [0, 2.1])
def test_fresh_busy_release_after_any_wait_is_one_ordinary_choice(tmp_path, delay):
    async def run():
        root = tmp_path / "self"
        create(root, "私は慎重だ。", [])
        body, backend = BusyBody(), Trace("A", "B")
        stop, worker, session = await started(root, backend, body)
        exe, p = session.execution, session.perception
        try:
            await until(lambda: "EAT" in exe.busy and not exe.runs)
            original = exe.busy["EAT"]
            seq = body.sequence
            # Stale sequence and unrelated session cannot release the grant.
            body.frames.put_nowait(Frame(*body.identity, seq, seq, (
                State("BodyBusy", 0, "EAT"),
            )))
            stale = Frame(*body.identity, seq + 1, seq + 1, (State("BodyBusy", 0, "EAT"),))
            body.frames.put_nowait(replace(stale, session_id="other-session"))
            body.blocked = None
            await p.wait_through(body.publish())
            base = len(p._subscriptions)
            await asyncio.sleep(delay)
            # Neither loss of proof nor elapsed time becomes a grant.
            assert exe.busy["EAT"] is original and len(p._subscriptions) == base
            assert exe.selection_blocked("EAT") and len(backend.prompts) == 1
            for _ in range(4):
                await p.wait_through(body.publish())
            assert len(backend.prompts) == 1

            body.blocked = 0
            await p.wait_through(body.publish())
            await until(lambda: exe.defers == 1)
            assert not exe.busy and len(p._subscriptions) == base - 1
            assert len(backend.prompts) == 2
            assert backend.prompts[1]["options"]["A"]["skill"]["skill_id"] == "EAT"
            assert body.calls == ["EAT"] and [r["reason"] for r in events(session, "RUN_ENDED")] == ["BUSY"]
            for _ in range(6):
                await p.wait_through(body.publish())
            assert len(backend.prompts) == 2  # No automatic action replay.
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
        assert not exe.busy

    asyncio.run(run())


@pytest.mark.parametrize("replacement", [False, True])
def test_busy_subscription_discarded_with_body_or_session(tmp_path, replacement):
    async def run():
        root = tmp_path / "self"
        create(root, "私は慎重だ。", [])
        body, backend = BusyBody(), Trace("A")
        stop, worker, session = await started(root, backend, body)
        exe, p = session.execution, session.perception
        try:
            await until(lambda: "EAT" in exe.busy and not exe.runs)
            count = len(p._subscriptions)
            if replacement:
                body.sequence += 1
                body.frames.put_nowait(Frame(*body.identity, body.sequence, body.sequence,
                                             (State("BodyHealth", 0),), body_change="DIED"))
                await p.wait_through(body.sequence)
                await until(lambda: not exe.busy)
                assert len(p._subscriptions) < count
                body.hunger, body.blocked = 20, 0
                body.sequence += 1
                body.frames.put_nowait(Frame(*body.identity, body.sequence, body.sequence,
                                             body.states(), body_change="RESTORED"))
                await p.wait_through(body.sequence)
                await asyncio.sleep(.02)
                assert not exe.busy and len(backend.prompts) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
        assert not exe.busy and not p._subscriptions and not body.connected
        assert body.calls == ["EAT"]

    asyncio.run(run())
