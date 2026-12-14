"""One fixed, short A3 DIRECT reflex. No pending trigger or cognition."""

import asyncio
import logging
from uuid import uuid4

from .decision import BRACE
from .plugins import Ref


class Reflex:
    def __init__(self, action, continuity):
        self.action = action
        self.continuity = continuity
        self.running = None

    def observe(self, observation):
        state = observation.state
        cap = self.action.capability
        if state.subject != "self" or state.value != 1 or "BRACE" not in cap.operations:
            return
        if self.running is not None and not self.running.done():
            return
        self.running = asyncio.create_task(self._run())

    async def _run(self):
        cap = self.action.capability
        p = cap.perception
        ref = Ref(p.self_id, p.session_id, str(uuid4()), str(uuid4()))
        detail = dict(
            run_id=ref.run_id,
            request_id=ref.request_id,
            skill_id=BRACE.skill_id,
            version=BRACE.version,
            target=BRACE.target,
            goal_id="reflex:threat",
            identifier="REFLEX",
            before=cap.current(),
            before_sequence=p.sequence,
        )
        self.continuity.record(ref.session_id, "RUN_STARTED", "Reflex", detail.copy())
        outcome, reason = "UNKNOWN", "ACTION_ERROR"
        try:
            result = await self.action.run(BRACE, ref)
            outcome, reason = result.outcome, result.reason
        except asyncio.CancelledError:
            reason = "CANCELLED_AFTER_DISPATCH"
        except Exception:
            logging.exception("Reflex action failed")
        finally:
            self.continuity.record(
                ref.session_id,
                "RUN_ENDED",
                "Reflex",
                dict(
                    detail,
                    outcome=outcome,
                    reason=reason,
                    after=cap.current(),
                    after_sequence=p.sequence,
                ),
            )

    async def close(self):
        if self.running is not None:
            self.running.cancel()
            await asyncio.gather(self.running, return_exceptions=True)
