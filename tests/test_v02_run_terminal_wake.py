"""A retired Run can expose a fitted ordinary choice without a new body frame."""
import asyncio

import pytest

from relay_v02.decision import Context
from relay_v02.execution import Execution
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_choice_restoration import Backend, Body, choices, unchanged


@pytest.mark.parametrize("restored", [True, False])
def test_unadmitted_shortage_question_releases_only_a_new_need_episode(tmp_path, restored, monkeypatch):
    async def exercise():
        # Control scheduling only: the first selected Run is registered but
        # waits before entering Execution, so the ordinary serve loop can
        # consume another pending edge while its target is still occupied.
        entered, release = asyncio.Event(), asyncio.Event()
        execute = Execution._execute
        compile_context = Context.compile
        empty_compiles = []

        async def delayed(self, run, candidate):
            entered.set()
            await release.wait()
            await execute(self, run, candidate)

        def counted(self, *args, **kwargs):
            compiled = compile_context(self, *args, **kwargs)
            if compiled is None and tuple(self.active()):
                empty_compiles.append(self.capability.perception.sequence)
            return compiled

        monkeypatch.setattr(Execution, "_execute", delayed)
        monkeypatch.setattr(Context, "compile", counted)
        root = tmp_path / "self"
        create(root, "見たことから考え、空腹を満たしたい。", [])
        body = Body(("EAT",), hunger=17, bread=0)
        backend = Backend("QUESTION", "DEFER")
        stop, worker, session = await started(root, backend, body)
        try:
            execution = session.execution
            await asyncio.wait_for(entered.wait(), 2)
            assert choices(backend) == [["QUESTION"]]
            (run,) = execution.runs.values()
            opening = run.question.opening_sequence
            body.hunger = 20  # Positively end the original shortage episode.
            await session.perception.wait_through(body.publish())
            if restored:
                body.hunger = 17  # Same quantity but a new confirmed NeedEpisode.
                await session.perception.wait_through(body.publish())
                current = execution.capability.question()
                assert current is not None and current.question_opening > opening
                assert current.skill.target == run.detail["target"]
            else:
                assert execution.capability.question() is None

            # An independent recognition edge, as in the observed trace. Use
            # the real serve/decide/compile path, not a mocked compile result.
            execution.pending.set()
            sequence = session.perception.sequence
            await until(lambda: any(seq >= sequence for seq in empty_compiles))
            await until(lambda: not execution.pending.is_set() and not execution.recognition.locked())
            assert choices(backend) == [["QUESTION"]] and len(execution.runs) == 1
            release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (terminal,) = events(session, "RUN_ENDED")
            assert terminal["reason"] == "STALE_QUESTION"
            assert not terminal.get("think_admitted") and not execution.runs
            assert not backend.admissions
            if restored:
                await until(lambda: execution.defers == 1)
            await unchanged(session, body)
            assert choices(backend) == [["QUESTION"]] + ([["QUESTION"]] if restored else [])
            assert len(events(session, "RUN_ENDED")) == 1 and not body.writes
        finally:
            release.set()
            backend.finish_question.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(exercise())
