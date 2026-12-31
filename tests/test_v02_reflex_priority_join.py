"""The real Runtime priority join must not cancel the old writer twice."""
import asyncio

import pytest

from relay_v02.execution import Run
from relay_v02.plugins import Ref
from relay_v02.storage import create
from test_v02_b1_stop import started
from test_v02_reflex_cue_runtime import DirectionalCueBody
from test_v02_reflex_evasion import AlwaysDefer


def test_cancelled_reflex_join_leaves_old_stop_owner_untouched(tmp_path):
    async def scenario():
        world = DirectionalCueBody()
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        entered, stopping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        first_cancels = 0
        second_cancels = 0
        run = None
        wait_join = None

        async def old_writer():
            nonlocal first_cancels, second_cancels
            entered.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                first_cancels += 1
                stopping.set()
                try:
                    # The existing physical writer retains its exclusive
                    # STOP/retirement responsibility during this await.
                    await release.wait()
                except asyncio.CancelledError:
                    second_cancels += 1
                    raise
            finally:
                session.execution.runs.pop("old-run", None)

        try:
            task = asyncio.create_task(old_writer())
            run = Run(Ref(*world.identity, "old-run", "old-request"),
                      {"operation": "MOVE"}, task=task, entered=True, action_started=True)
            session.execution.runs["old-run"] = run
            await asyncio.wait_for(entered.wait(), 2)
            wait_join = asyncio.create_task(session.reflex._preempt_response("MOVE"))
            await asyncio.wait_for(stopping.wait(), 2)
            # Equivalent cancellation edge to an interrupted L0 waiting for
            # the old owner. The owner must still settle independently.
            wait_join.cancel()
            with pytest.raises(asyncio.CancelledError):
                await wait_join
            await asyncio.sleep(0)
            assert not task.done() and first_cancels == 1 and second_cancels == 0
            assert not world.calls
            release.set()
            await asyncio.wait_for(task, 2)
            assert first_cancels == 1 and second_cancels == 0
            assert not session.execution.runs and not world.calls
        finally:
            release.set()
            if wait_join is not None and not wait_join.done():
                wait_join.cancel()
                await asyncio.gather(wait_join, return_exceptions=True)
            if run is not None and run.task is not None and not run.task.done():
                await asyncio.gather(run.task, return_exceptions=True)
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
