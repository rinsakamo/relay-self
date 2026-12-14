"""A3 local run lifecycle. DECISION and PICK serialize; actions do not."""

import asyncio
from collections import deque
from dataclasses import dataclass, replace
from uuid import uuid4

from .plugins import Ref


@dataclass(frozen=True)
class Result:
    ref: Ref
    outcome: str | None
    reason: str
    issued_sequence: int = -1


class Action:
    def __init__(self, world, capability):
        self.world = world
        self.capability = capability

    async def run(self, skill, ref):
        p = self.capability.perception
        fields = {
            "EAT": ((skill.meter, "self"), ("Inventory", skill.target)),
            "REST": ((skill.meter, "self"), ("Stationary", "self")),
            "BRACE": (("Threat", "self"),),
            "MOVE": (("AtShelter", "self"),),
        }[skill.operation]
        before = tuple(p.get(*key).state.value for key in fields)
        issued = p.sequence
        evidence = deque(maxlen=16)

        def collect(frame):
            values = {(state.type, state.subject): state.value for state in frame.percepts}
            if any(key in values for key in fields):
                evidence.append((frame.sequence, tuple(values.get(key) for key in fields)))

        unsubscribe = p.subscribe_frames(collect)
        try:
            try:
                async with asyncio.timeout(2):
                    receipt = await self.world.operate(skill.operation, skill.target, ref)
                    if receipt.ref != ref:
                        return Result(ref, "UNKNOWN", "UNMATCHED_RESPONSE")
                    if receipt.sequence is None:
                        return Result(ref, None, receipt.reason, issued)
                    if receipt.sequence <= issued:
                        return Result(ref, "UNKNOWN", "STALE_OBSERVATION")
                    await p.wait_through(receipt.sequence)
            except TimeoutError:
                return Result(ref, "UNKNOWN", "NO_OBSERVATION")
            after = next((values for seq, values in evidence if seq == receipt.sequence), None)
            if after is None or None in after or None in before:
                return Result(ref, "UNKNOWN", "MISSING_EVIDENCE")
            increased = after[0] > before[0]
            changed = {
                "EAT": lambda: increased and after[1] == before[1] - 1,
                "REST": lambda: increased and after[1] == 1,
                "BRACE": lambda: before[0] == 1 and after[0] == 0,
                "MOVE": lambda: before[0] == 0 and after[0] == 1,
            }[skill.operation]()
            return (
                Result(ref, "SUCCESS", "OBSERVED")
                if changed
                else Result(ref, "FAILED", "NO_EFFECT")
            )
        finally:
            unsubscribe()


@dataclass
class Run:
    ref: Ref
    detail: dict
    task: asyncio.Task | None = None
    action_started: bool = False


class Execution:
    def __init__(self, capability, cognition, action, continuity):
        self.capability = capability
        self.cognition = cognition
        self.action = action
        self.continuity = continuity
        self.pending = asyncio.Event()
        self.defers = 0
        self.runs = {}
        self.recognition = asyncio.Lock()
        self.busy = {}
        cognition.context.active = self.active
        cognition.context.blocked = self.busy.__contains__

    def active(self):
        return (run.detail.copy() for run in self.runs.values())

    def available(self, candidate):
        # Do not reject an identifier just because Goal strength changed during inference.
        return any(
            current.skill == candidate.skill and current.goal_id == candidate.goal_id
            for current in self.capability.candidates(goal_limit=None)
        )

    def cancel(self, run_id):
        run = self.runs.get(run_id)
        if run is None or run.task is None:
            return False
        # The spawned task writes exactly one terminal result, even if it has not started.
        if run.detail.get("cancel_requested"):
            return False
        run.detail["cancel_requested"] = True
        if run.detail.get("entered"):
            run.task.cancel()
        return True

    def _watch_busy(self, operation, issued):
        if operation in self.busy:
            return
        p = self.capability.perception
        token = None
        timer = None

        def dispose():
            p.unsubscribe(token)
            timer.cancel()
            self.busy.pop(operation, None)

        def check(observation):
            if (
                observation.state.subject == operation
                and observation.state.value == 0
                and observation.frame is not None
                and observation.frame.sequence > issued
            ):
                dispose()
                self.pending.set()

        token = p.subscribe(("BodyBusy",), check)
        timer = asyncio.get_running_loop().call_later(2, dispose)
        self.busy[operation] = dispose
        # Register first, then read. UNKNOWN does not count as a release.
        check(p.get("BodyBusy", operation))

    def _record(self, ref, kind, detail):
        self.continuity.record(ref.session_id, kind, "Execution", detail.copy())

    def _detail(self, ref, skill, goal_id, identifier):
        cap = self.capability
        return dict(
            run_id=ref.run_id,
            request_id=ref.request_id,
            skill_id=skill.skill_id,
            operation=skill.operation,
            version=skill.version,
            target=skill.target,
            goal_id=goal_id,
            identifier=identifier,
            before=cap.current(),
            before_sequence=cap.perception.sequence,
        )

    def _end(self, ref, detail, result):
        cap = self.capability
        self._record(
            ref,
            "RUN_ENDED",
            dict(
                detail,
                outcome=result.outcome,
                reason=result.reason,
                after=cap.current(),
                after_sequence=cap.perception.sequence,
            ),
        )

    async def _execute(self, run, candidate):
        run.detail["entered"] = True
        ref, skill = run.ref, candidate.skill
        result = Result(ref, None, "CANCELLED")
        child = None
        try:
            if run.detail.get("cancel_requested"):
                return
            if skill.profile == "ROUTINE":
                async with self.recognition:
                    pick_ref = self._ref()
                    pick_detail = self._detail(
                        pick_ref,
                        replace(skill, skill_id="PICK", profile="SELECT"),
                        candidate.goal_id,
                        "PICK",
                    )
                    pick_detail["parent_run_id"] = ref.run_id
                    self._record(pick_ref, "RUN_STARTED", pick_detail)
                    picked = None
                    pick_reason = "NO_TARGET_SELECTED"
                    try:
                        picked = await self.cognition.decide(pick=candidate)
                    except asyncio.CancelledError:
                        pick_reason = "CANCELLED"
                        raise
                    except Exception:
                        pick_reason = "SELECT_ERROR"
                        raise
                    finally:
                        selected = picked is not None and picked[1] is not None
                        if selected:
                            pick_detail["selected_target"] = picked[1].skill.target
                        self._end(
                            pick_ref,
                            pick_detail,
                            Result(
                                pick_ref,
                                "SUCCESS" if selected else None,
                                "SELECTED_TARGET" if selected else pick_reason,
                            ),
                        )
                    if picked is None or picked[1] is None:
                        result = Result(ref, None, "NO_TARGET_SELECTED")
                        return
                    choice_id, concrete = picked
                    skill = concrete.skill
                    if skill not in self.capability.foods() or any(
                        other is not run
                        and other.detail["operation"] == skill.operation
                        and other.detail["target"] == skill.target
                        for other in self.runs.values()
                    ):
                        result = Result(ref, None, "TARGET_INVALID_OR_DUPLICATE")
                        return
                    child_ref = self._ref()
                    child = self._detail(child_ref, skill, candidate.goal_id, choice_id)
                    child["parent_run_id"] = ref.run_id
                    run.detail["bound_target"] = skill.target
                    self._record(child_ref, "RUN_STARTED", child)
            else:
                child_ref = ref
            run.action_started = True
            result = await self.action.run(skill, child_ref)
            if result.reason == "BUSY":
                self._watch_busy(skill.operation, result.issued_sequence)
        except asyncio.CancelledError:
            if run.action_started:
                result = Result(ref, "UNKNOWN", "CANCELLED_AFTER_DISPATCH")
        except Exception:
            result = Result(ref, "UNKNOWN", "ACTION_ERROR")
            raise
        finally:
            if child is not None:
                self._end(child_ref, child, result)
            self._end(
                ref,
                {k: v for k, v in run.detail.items() if k not in ("entered", "cancel_requested")},
                result,
            )
            self.runs.pop(ref.run_id)
            if result.reason != "BUSY":
                self.pending.set()

    def _ref(self, run_id=None):
        p = self.capability.perception
        return Ref(p.self_id, p.session_id, run_id or str(uuid4()), str(uuid4()))

    async def serve(self, stop):
        try:
            async with asyncio.TaskGroup() as tasks:
                while not stop.is_set():
                    await self.pending.wait()
                    if stop.is_set():
                        break
                    async with self.recognition:
                        selection = await self.cognition.decide(self.pending)
                        if selection is None or stop.is_set():
                            continue
                        identifier, candidate = selection
                        if candidate is None:
                            self.defers += 1
                            continue
                        self.defers = 0
                        skill = candidate.skill
                        if not self.available(candidate) or self.cognition.context.blocked(
                            skill.operation
                        ):
                            continue
                        if any(
                            r["operation"] == skill.operation
                            and (
                                r["target"] == skill.target or r.get("bound_target") == skill.target
                            )
                            for r in self.active()
                        ):
                            continue
                        ref = self._ref()
                        detail = self._detail(ref, skill, candidate.goal_id, identifier)
                        for kind in ("SELECTED", "RUN_STARTED"):
                            self._record(ref, kind, detail)
                        run = Run(ref, detail)
                        self.runs[ref.run_id] = run
                        run.task = tasks.create_task(self._execute(run, candidate))
                for run_id in tuple(self.runs):
                    self.cancel(run_id)
        finally:
            for dispose in tuple(self.busy.values()):
                dispose()
