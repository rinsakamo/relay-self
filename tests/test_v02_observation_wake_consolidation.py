"""One post-refresh wake; independent release before/after first SELECT compile."""

import asyncio

import pytest

from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_choice_restoration import Backend, Body, choices, unchanged


class GatedBackend(Backend):
    def __init__(self, after_compile):
        super().__init__("DIG", "DEFER", "DEFER")
        self.after_compile = after_compile
        self.compiled = asyncio.Event()
        self.answer = asyncio.Event()

    async def select(self, prompt, identifiers):
        reply = await super().select(prompt, identifiers)
        if len(self.prompts) == 2:
            self.compiled.set()
            if self.after_compile:
                await self.answer.wait()
        return reply


@pytest.mark.parametrize("after_compile", [False, True], ids=["IMP38-before", "SIM39-after"])
def test_body_release_is_covered_by_current_compile_or_one_next_choice(tmp_path, after_compile):
    async def run():
        root = tmp_path / "self"
        create(root, "体力を大事にしながら、安全に材料を集めたい。", [])
        body = Body(("DIG", "REST"))
        backend = GatedBackend(after_compile)
        stop, worker, session = await started(root, backend, body)
        exe, p = session.execution, session.perception
        held = False
        try:
            await until(lambda: "DIG" in exe.busy and not exe.runs)
            await until(lambda: not exe.recognition.locked())
            assert choices(backend) == [["DIG"]]
            if not after_compile:
                await exe.cognition.slot.acquire()
                held = True
            body.health = 12
            await p.wait_through(body.publish())
            if after_compile:
                await asyncio.wait_for(backend.compiled.wait(), 2)
                assert choices(backend) == [["DIG"], ["REST"]]
            else:
                await until(lambda: exe.recognition.locked() and not exe.pending.is_set())
                assert choices(backend) == [["DIG"]]
            body.available = None
            await p.wait_through(body.publish())
            assert "DIG" in exe.busy
            body.available = True
            await p.wait_through(body.publish())
            assert "DIG" not in exe.busy
            exe.recheck_body_availability(exe._ref(), p.body_epoch)  # matching terminal duplicate
            await p.wait_through(body.publish())
            if held:
                exe.cognition.slot.release()
                held = False
            backend.answer.set()
            count = 3 if after_compile else 2
            await until(lambda: len(backend.prompts) == count)
            await unchanged(session, body)
            expected = [["DIG"], ["REST"], ["REST", "DIG"]] if after_compile else [["DIG"], ["REST", "DIG"]]
            assert choices(backend) == expected
            assert len(body.writes) == 1  # never replay the original DIG
        finally:
            if held:
                exe.cognition.slot.release()
            backend.answer.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
