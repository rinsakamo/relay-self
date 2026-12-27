"""An expired, definitely-unsent compact rebuild can leave other useful decisions."""

import asyncio

from relay_v02.decision import THINK_REBUILD_DEADLINE
from relay_v02.plugins import PreDispatchContextOverflow
from test_v02_a2 import until
from test_v02_b1_stop import events
from test_v02_b4_chat import ChatBody, seen
from test_v02_l2_compact_guards import NOTE, SPEECH, GuardBackend, opened, stable
from test_v02_think_input_recovery import options


def test_expired_rebuild_with_eat_reopens_only_alternative_then_fresh_premise(tmp_path):
    async def run():
        backend, body = GuardBackend("REPLY"), ChatBody(hunger=20)
        stop, worker, session = await opened(tmp_path / "self", backend, body, [NOTE], seconds=.06)
        cognition = session.execution.cognition
        try:
            body.hunger = 12
            await seen(session, body, SPEECH)
            await until(lambda: len(backend.requests) == 1)
            assert set(options(backend.selects[0])) == {"EAT", "REPLY"}
            request = backend.requests[0]
            request.reply.set_exception(PreDispatchContextOverflow("full prepared input too large"))
            await asyncio.wait_for(request.stop_requested.wait(), 1)
            await asyncio.sleep(.1)
            request.proof.set_result(True)
            await until(lambda: session.execution.defers == 1)
            assert len(backend.selects) == 2 and len(backend.inputs) == 1
            assert not backend.submissions and not body.sent
            assert options(backend.selects[1]) == {"EAT": "A"}
            (ended,) = events(session, "RUN_ENDED")
            assert ended["reason"] == THINK_REBUILD_DEADLINE and ended["outcome"] is None
            assert not cognition.slot.locked() and cognition._reusable
            await stable(session, body)
            assert len(backend.selects) == 2 and len(backend.inputs) == 1
            assert body.bread == 1
            assert "REPLY" not in {c.skill.skill_id for c in cognition.context.presentable()}
            # Only a real change of required input evidence revives the initial
            # speech; no duplicate delivery from the failed, unsubmitted request.
            backend.resume_next = True
            body.hunger = 11
            await session.perception.wait_through(body.publish())
            await until(lambda: len(body.sent) == 1)
            await stable(session, body)
            assert len(backend.inputs) == 2 and len(backend.submissions) == 1
            assert body.sent[0][0].speech == SPEECH
            assert request.stop_calls == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())
