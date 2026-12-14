"""Event-driven, sequential DIRECT subset. Results never write Goal Space."""

import asyncio
from dataclasses import dataclass
from uuid import uuid4

from .plugins import Ref


@dataclass(frozen=True)
class Result:
    ref: Ref
    outcome: str | None
    reason: str


class Action:
    def __init__(self, world, capability):
        self.world = world
        self.capability = capability

    async def run(self, skill, ref):
        cap = self.capability
        before = cap.current()
        p = cap.perception
        issued = p.sequence
        receipt = await self.world.operate(skill.operation, skill.target, ref)
        if receipt.ref != ref:
            return Result(ref, "UNKNOWN", "UNMATCHED_RESPONSE")
        if receipt.sequence is None:
            return Result(ref, None, receipt.reason)
        if receipt.sequence <= issued:
            return Result(ref, "UNKNOWN", "STALE_OBSERVATION")
        try:
            async with asyncio.timeout(2):
                await p.wait_through(receipt.sequence)
        except TimeoutError:
            return Result(ref, "UNKNOWN", "NO_OBSERVATION")
        fields = [p.get(skill.meter)]
        if skill.skill_id == "EAT":
            fields.append(p.get("Inventory", skill.target))
        else:
            fields.append(p.get("Stationary"))
        if any(
            o.frame is None or o.frame.sequence != receipt.sequence or o.state.value is None
            for o in fields
        ):
            return Result(ref, "UNKNOWN", "MISSING_EVIDENCE")
        after = cap.current()
        if skill.skill_id == "EAT":
            changed = after["bread"] == before["bread"] - 1 and after["hunger"] > before["hunger"]
        else:
            changed = after["health"] > before["health"] and after["stationary"] == 1
        return Result(ref, "SUCCESS", "OBSERVED") if changed else Result(ref, "FAILED", "NO_EFFECT")


class Execution:
    def __init__(self, capability, cognition, action, continuity):
        self.capability = capability
        self.cognition = cognition
        self.action = action
        self.continuity = continuity
        self.pending = asyncio.Event()
        self.defers = 0

    async def serve(self, stop):
        while not stop.is_set():
            await self.pending.wait()
            if stop.is_set():
                return
            selection = await self.cognition.decide(self.pending)
            if selection is None or stop.is_set():
                continue
            identifier, candidate = selection
            if candidate is None:
                self.defers += 1
                continue
            self.defers = 0
            cap = self.capability
            if candidate not in cap.candidates():
                continue
            p = cap.perception
            skill = candidate.skill
            ref = Ref(p.self_id, p.session_id, str(uuid4()), str(uuid4()))
            detail = dict(
                run_id=ref.run_id,
                request_id=ref.request_id,
                skill_id=skill.skill_id,
                version=skill.version,
                target=skill.target,
                goal_id=candidate.goal_id,
                identifier=identifier,
                before=cap.current(),
                before_sequence=p.sequence,
            )
            for kind in ("SELECTED", "RUN_STARTED"):
                self.continuity.record(p.session_id, kind, "Execution", detail)
            result = await self.action.run(skill, ref)
            self.continuity.record(
                p.session_id,
                "RUN_ENDED",
                "Execution",
                dict(
                    detail,
                    outcome=result.outcome,
                    reason=result.reason,
                    after=cap.current(),
                    after_sequence=p.sequence,
                ),
            )
            self.pending.set()
