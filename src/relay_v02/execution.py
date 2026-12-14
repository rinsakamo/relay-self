"""A3 local run lifecycle. DECISION and PICK serialize; actions do not."""

import asyncio
from collections import deque
from dataclasses import dataclass, replace
from uuid import uuid4

from .chat import SpeechBinding
from .plugins import ChatReceipt, Ref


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

    async def communicate(self, binding, text, ref):
        p = self.capability.perception
        route = binding.speech.route
        if (
            binding.session_id != p.session_id
            or ref.session_id != p.session_id
            or ref.self_id != p.self_id
            or route is None
        ):
            return Result(ref, None, "STALE_CHAT_BINDING")
        send = getattr(self.world, "send_chat", None)
        if "CHAT" not in self.capability.operations or send is None:
            return Result(ref, None, "CHAT_UNAVAILABLE")
        try:
            async with asyncio.timeout(2):
                receipt = await send(binding, text, ref)
        except OSError:
            return Result(ref, "UNKNOWN", "CHAT_UNCONFIRMED")
        if not isinstance(receipt, ChatReceipt) or receipt.ref != ref or receipt.binding != binding:
            return Result(ref, "UNKNOWN", "CHAT_UNMATCHED")
        if receipt.status == "SENT":
            return Result(ref, "SUCCESS", "CHAT_SENT")
        if receipt.status == "REJECTED":
            return Result(ref, "FAILED", "CHAT_REJECTED")
        return Result(ref, "UNKNOWN", "CHAT_UNCONFIRMED")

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
    speech: SpeechBinding | None = None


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
        binding = candidate.speech
        if binding is not None:
            event = binding.speech.sequence
            if (
                binding.session_id != self.capability.perception.session_id
                or any(
                    r.speech is not None
                    and r.speech.session_id == binding.session_id
                    and r.speech.speech.sequence == event
                    for r in self.runs.values()
                )
                or any(
                    entry["session_id"] == binding.session_id
                    and entry["event_type"] == "RUN_ENDED"
                    and entry["payload"].get("speech_event") == event
                    for entry in reversed(self.continuity.history)
                )
            ):
                return False
        return any(
            current.skill == candidate.skill
            and current.goal_id == candidate.goal_id
            and current.speech == binding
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
            if run.detail.get("cancel_requested") or self.cognition.stop.is_set():
                return
            if run.speech is not None:
                async with self.recognition:
                    reply = await self.cognition.reply(run.speech, ref)
                    if self.cognition.stop.is_set() or run.detail.get("cancel_requested"):
                        return
                    if reply is None:
                        result = Result(ref, "FAILED", "NO_CHAT_REPLY")
                        return
                    if reply.source.ref != ref or reply.source.binding != run.speech:
                        result = Result(ref, "UNKNOWN", "UNMATCHED_THINK")
                        return
                    self._apply_understanding(run, reply)
                # Cognitive delivery is complete; the still-active Run owns its receipt.
                # The WorldBody adapter owns transport ordering for independent sends.
                if self.cognition.stop.is_set() or run.detail.get("cancel_requested"):
                    return
                run.action_started = True
                result = await self.action.communicate(run.speech, reply.text, ref)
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
            if self.cognition.stop.is_set():
                return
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
            if run.speech is not None:
                goal = self.capability.goals.get(candidate.goal_id)
                if goal is not None and goal.speech == run.speech:
                    self.capability.goals.pop(candidate.goal_id)
            if result.reason != "BUSY":
                self.pending.set()

    def _apply_understanding(self, run, reply):
        run.detail["understanding_update"] = reply.delta_status
        if reply.delta_status != "PROPOSED":
            return
        ref = run.ref
        store = self.cognition.context.state.understanding
        try:
            changes = store.apply_think(
                reply.source.revision,
                reply.source.presented_ids,
                reply.changes,
                dict(
                    session_id=ref.session_id,
                    run_id=ref.run_id,
                    request_id=ref.request_id,
                    speech_event=run.speech.speech.sequence,
                ),
            )
        except ValueError:
            run.detail["understanding_update"] = "REJECTED"
        else:
            run.detail["understanding_update"] = "APPLIED" if changes else "UNCHANGED"
            if changes:
                run.detail["understanding_changes"] = changes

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
                        if candidate.speech is not None:
                            detail["speech_event"] = candidate.speech.speech.sequence
                        for kind in ("SELECTED", "RUN_STARTED"):
                            self._record(ref, kind, detail)
                        run = Run(ref, detail, speech=candidate.speech)
                        self.runs[ref.run_id] = run
                        run.task = tasks.create_task(self._execute(run, candidate))
                for run_id, run in tuple(self.runs.items()):
                    # Cognition already invalidates its wait. A second task cancellation
                    # here would interrupt the single attempt to prove inference stopped.
                    if run.action_started:
                        self.cancel(run_id)
        finally:
            for dispose in tuple(self.busy.values()):
                dispose()
