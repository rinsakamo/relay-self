"""Ordinary accepted Body observations can detect an external BUSY release."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_choice_restoration import Backend, Body, choices, unchanged


@pytest.mark.parametrize("available", [True, False, None])
@pytest.mark.parametrize("loss", [0, None])
@pytest.mark.parametrize("world_changed", [True, False])
def test_observed_external_busy_release(tmp_path, available, loss, world_changed):
    async def run():
        root = tmp_path / "self"
        create(root, "安全なものを集めたい。", [])
        body = Body(("DIG",))
        backend = Backend("DIG", "DEFER")
        stop, worker, session = await started(root, backend, body)
        exe, p = session.execution, session.perception
        try:
            await until(lambda: "DIG" in exe.busy and not exe.runs)
            body.hand = loss
            await p.wait_through(body.publish())
            if world_changed:
                body.world = "minecraft:the_nether"
            body.available, body.hand = available, 1
            await p.wait_through(body.publish())
            if available is True:
                await until(lambda: exe.defers == 1)
            await unchanged(session, body)
            assert choices(backend) == ([["DIG"], ["DIG"]] if available is True else [["DIG"]])
            assert ("DIG" in exe.busy) is (available is not True)
            # The pre-existing terminal callback cannot replay a restored grant.
            exe.recheck_body_availability(exe._ref(), p.body_epoch)
            await unchanged(session, body)
            assert len(backend.prompts) == (2 if available is True else 1)
            assert [r["reason"] for r in events(session, "RUN_ENDED")] == ["BUSY"]
            assert len(body.writes) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert not exe.busy and not exe._observed_busy

    asyncio.run(run())


def test_positive_readback_requires_fresh_frame_and_no_hold_or_own_run(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "安全なものを集めたい。", [])
        body = Body(("DIG",))
        backend = Backend("DIG", "DEFER")
        stop, worker, session = await started(root, backend, body)
        exe, p = session.execution, session.perception
        try:
            await until(lambda: "DIG" in exe.busy and not exe.runs)
            body.available = True
            old = p.body_frame
            exe.observe_busy_release(replace(old, sequence=old.sequence + 1, session_id="foreign"))
            assert "DIG" in exe.busy
            # A positively latched global hold dominates an inconsistent True.
            body.physical_authority_held = True
            await p.wait_through(body.publish())
            assert "DIG" in exe.busy
            body.physical_authority_held = False
            # Drive the local guard on a pending owned physical run; no fake action.
            for started_action in (False, True):
                exe.runs["own"] = SimpleNamespace(
                    action_started=started_action, detail={"operation": "DIG"},
                )
                try:
                    exe.observe_busy_release(p.body_frame)
                    assert "DIG" in exe.busy
                finally:
                    del exe.runs["own"]
            # Confirmed availability alone is not a valid L1 choice with no hand.
            body.hand = 0
            await p.wait_through(body.publish())
            await unchanged(session, body)
            assert "DIG" not in exe.busy and len(backend.prompts) == 1
            body.hand = 1
            await p.wait_through(body.publish())
            await until(lambda: exe.defers == 1)
            assert len(backend.prompts) == 2 and len(body.writes) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
