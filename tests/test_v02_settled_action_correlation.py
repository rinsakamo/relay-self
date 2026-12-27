"""Independent Runtime/Action boundary test, mock transport with actual frame validation.
This does not claim a Native WAL commit; cancellation is caught by the simulated
adapter as if its terminal writer already returned. The implementation must
still run normal Action receipt and frame correlation before preserving Result.
"""

import asyncio
from dataclasses import replace

import pytest

from relay_v02.look import LOOK_REASON
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Flat, Trace


class SettledWorld(Flat):
    def __init__(self, mode):
        super().__init__(move=False, sheep=True)
        self.mode = mode
        self.issued = asyncio.Event()
        self.session = None
        self.release = asyncio.Event()

    async def operate(self, operation, target, ref):
        receipt = await super().operate(operation, target, ref)
        await self.session.perception.wait_through(receipt.sequence)
        self.issued.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            # Simulated only: adapter returns its already settled receipt.
            pass
        if self.mode == "legacy":
            return Receipt(ref, receipt.sequence, LOOK_REASON)
        if self.mode == "wrong-native":
            return replace(receipt, native_session="other")
        if self.mode == "wrong-ref":
            return replace(receipt, ref=replace(ref, request_id="foreign"))
        if self.mode == "wrong-before":
            return replace(receipt, before_sequence=receipt.before_sequence + 1)
        return receipt


@pytest.mark.parametrize(
    "mode", ["correlated", "legacy", "wrong-native", "wrong-ref", "wrong-before"]
)
def test_cancel_after_frame_preserves_only_correlated_action_result(tmp_path, mode):
    async def scenario():
        root = tmp_path / "self"
        create(root, "観測する。", [])
        world = SettledWorld(mode)
        stop, worker, session = await started(root, Trace(choose="LOOK"), world)
        world.session = session
        try:
            await asyncio.wait_for(world.issued.wait(), 2)
            await until(lambda: any(run.action_started for run in session.execution.runs.values()))
            run = next(run for run in session.execution.runs.values() if run.action_started)
            assert session.execution.cancel(run.ref.run_id)
            await until(
                lambda: any(e["run_id"] == run.ref.run_id for e in events(session, "RUN_ENDED"))
            )
            ended = [e for e in events(session, "RUN_ENDED") if e["run_id"] == run.ref.run_id]
            assert len(ended) == 1
            if mode == "correlated":
                assert (ended[0]["outcome"], ended[0]["reason"]) == ("SUCCESS", LOOK_REASON)
                assert ended[0]["native_evidence"]["after"] > ended[0]["native_evidence"]["ack"]
            else:
                assert ended[0]["outcome"] != "SUCCESS"
        finally:
            world.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
