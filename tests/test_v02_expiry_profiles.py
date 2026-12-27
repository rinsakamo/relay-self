"""Independent focused external tests; no source mutation or real model."""

import asyncio
import json

import pytest

from relay_v02.decision import THINK_REBUILD_DEADLINE
from relay_v02.plugins import PreDispatchContextOverflow
from test_v02_a2 import until
from test_v02_b1_stop import events
from test_v02_l2_compact_guards import NOTE, GuardBackend, opened, stable
from test_v02_l2_compact_runtime import QuestionBody
from test_v02_think_input_recovery import ALTERNATIVES, options, scene


class AllProfiles(GuardBackend):
    def begin_imagine(self, request, *, admit, max_tokens=None):
        return self._prepare(request, {}, admit)

    def begin_dream(self, request, *, admit, max_tokens=None):
        return self._prepare(request, {}, admit)


@pytest.mark.parametrize("profile", ["QUESTION", "IMAGINE", "DREAM"])
def test_definite_rebuild_expiry_other_profiles(tmp_path, profile):
    async def run():
        backend = AllProfiles(profile)
        if profile == "QUESTION":
            body = QuestionBody()
            body.health = 16
            notes = []
        else:
            body, notes = scene(profile)
            notes = [NOTE] if profile == "IMAGINE" else notes[:2]
        stop, worker, session = await opened(tmp_path / "self", backend, body, notes, seconds=0.06)
        try:
            await until(lambda: len(backend.requests) == 1)
            assert ALTERNATIVES[profile] in options(backend.selects[0])
            full = json.loads(backend.inputs[0].prompt)
            assert (
                bool(full.get("understanding"))
                or bool(full.get("observed_objects"))
                or len(full.get("subjects", [])) > 1
            )
            request = backend.requests[0]
            request.reply.set_exception(PreDispatchContextOverflow("full prepared input overflow"))
            await asyncio.wait_for(request.stop_requested.wait(), 1)
            await asyncio.sleep(0.1)
            request.proof.set_result(True)
            await until(lambda: session.execution.defers == 1)
            (ended,) = events(session, "RUN_ENDED")
            assert ended["reason"] == THINK_REBUILD_DEADLINE and ended["outcome"] is None
            assert ALTERNATIVES[profile] in options(backend.selects[1])
            assert profile not in options(backend.selects[1])
            await stable(session, body)
            assert len(backend.selects) == 2 and len(backend.inputs) == 1
            assert not backend.submissions and request.stop_calls == 1
            assert session.execution.cognition._reusable
            print(
                profile,
                "initial",
                options(backend.selects[0]),
                "after",
                options(backend.selects[1]),
                "reason",
                ended["reason"],
                "posts",
                len(backend.submissions),
            )
        finally:
            for req in backend.requests:
                if not req.proof.done():
                    req.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_dream_rest_expires_during_rebuild_stop(tmp_path):
    async def run():
        profile = "DREAM"
        backend = AllProfiles(profile)
        body, notes = scene(profile)
        stop, worker, session = await opened(
            tmp_path / "self", backend, body, notes[:2], seconds=0.06
        )
        try:
            await until(lambda: len(backend.requests) == 1)
            request = backend.requests[0]
            request.reply.set_exception(PreDispatchContextOverflow("full prepared input overflow"))
            await asyncio.wait_for(request.stop_requested.wait(), 1)
            body.resting = 0
            await session.perception.wait_through(body.publish())
            await asyncio.sleep(0.1)
            request.proof.set_result(True)
            await until(lambda: bool(events(session, "RUN_ENDED")))
            await stable(session, body)
            (ended,) = events(session, "RUN_ENDED")
            assert not backend.submissions and len(backend.inputs) == 1
            assert ended["reason"] in {"DREAM_NOT_STARTED", "CANCELLED"}
            assert "DREAM" not in {
                c.skill.skill_id for c in session.execution.cognition.context.presentable()
            }
            assert all("DREAM" not in options(x) for x in backend.selects[1:])
            assert request.stop_calls == 1
            print(
                "expired rest",
                "L1",
                len(backend.selects),
                "reason",
                ended["reason"],
                "posts",
                len(backend.submissions),
            )
        finally:
            for req in backend.requests:
                if not req.proof.done():
                    req.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())
