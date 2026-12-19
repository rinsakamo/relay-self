"""A3 local run lifecycle. DECISION and PICK serialize; actions do not."""

import asyncio
from collections import deque
from dataclasses import dataclass, replace
from uuid import uuid4

from .chat import SpeechBinding
from .decision import active_target, adjacent_target, hostile_target, rest_site_ready
from .plugins import ChatReceipt, ObservedReceipt, Receipt, Ref
from .state import nonempty
from .think import CHAT_EPISTEMIC


@dataclass(frozen=True)
class Result:
    ref: Ref
    outcome: str | None
    reason: str
    issued_sequence: int = -1
    evidence: dict | None = None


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
        if not p.operation_ready(skill.operation):
            return Result(ref, None, "STALE_BINDING")
        if skill.operation == "REST" and not rest_site_ready(p):
            return Result(ref, None, "STALE_BINDING")
        if skill.operation == "ATTACK" and (
            (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.target != hostile_target(p)
        ):
            return Result(ref, None, "STALE_BINDING")
        adjacent = skill.operation == "MOVE" and skill.meter == "StepOpen"
        if adjacent and (
            (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.target != adjacent_target(p)
        ):
            return Result(ref, None, "STALE_BINDING")
        fields = skill.evidence_fields()
        before = tuple(p.get(*key).state.value for key in fields)
        issued = p.sequence
        evidence = deque(maxlen=16)
        # Keep the one matched starting frame across a slow consume or rest;
        # later observations may rotate out of the ordinary evidence window.
        preflight = None

        def collect(frame):
            nonlocal preflight
            values = {(state.type, state.subject): state.value for state in frame.percepts}
            if any(key in values for key in fields):
                item = (frame.sequence, tuple(values.get(key) for key in fields))
                evidence.append(item)
                if frame.native_probe == f"{ref.request_id}:before":
                    preflight = item

        unsubscribe = p.subscribe_frames(collect)
        try:
            try:
                timeout = 12 if getattr(self.world, "bounded_native_operations", False) is True else 2
                async with asyncio.timeout(timeout):
                    receipt = await self.world.operate(skill.operation, skill.target, ref)
                    if (
                        not isinstance(receipt, Receipt)
                        or receipt.ref != ref
                        or not nonempty(receipt.reason)
                        or (receipt.sequence is not None and type(receipt.sequence) is not int)
                        or (isinstance(receipt, ObservedReceipt) and receipt.sequence is None)
                    ):
                        return Result(ref, "UNKNOWN", "UNMATCHED_RESPONSE")
                    if receipt.sequence is None:
                        outcome = "UNKNOWN" if receipt.reason == "HOLD" else None
                        return Result(ref, outcome, receipt.reason, issued)
                    if receipt.sequence <= issued:
                        return Result(ref, "UNKNOWN", "STALE_OBSERVATION")
                    await p.wait_through(receipt.sequence)
            except TimeoutError:
                return Result(ref, "UNKNOWN", "NO_OBSERVATION")
            after = next((values for seq, values in evidence if seq == receipt.sequence), None)
            if isinstance(receipt, ObservedReceipt):
                matched = (
                    preflight[1]
                    if preflight and preflight[0] == receipt.before_sequence
                    else None
                )
                if after is not None and not receipt.corroborated(skill, matched, after):
                    return Result(ref, "UNKNOWN", "CONTRADICTORY_EVIDENCE")
                if (
                    after is None
                    or not receipt.matches(skill, issued)
                    or receipt.native_session != getattr(self.world, "native_session", None)
                    or (receipt.operation == "MOVE" and receipt.outcome == "SUCCESS"
                        and (receipt.reason, after[0]) not in (
                            ("OBSERVED_ARRIVAL", 1), ("OBSERVED_PROGRESS", 0)
                        ))
                ):
                    return Result(ref, "UNKNOWN", "UNMATCHED_EVIDENCE")
                return Result(
                    ref, receipt.outcome, receipt.reason, issued,
                    dict(native_session=receipt.native_session, before=receipt.before_sequence,
                         ack=receipt.ack_sequence, stop=receipt.stop_sequence, after=receipt.sequence),
                )
            if adjacent:
                return Result(ref, "UNKNOWN", "NO_CORRELATED_STEP")
            if skill.operation == "ATTACK":
                return Result(ref, "UNKNOWN", "NO_CORRELATED_HIT")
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
    entered: bool = False
    cancel_requested: bool = False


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
        if run.cancel_requested:
            return False
        run.cancel_requested = True
        if run.entered:
            run.task.cancel()
        return True

    async def invalidate_body(self):
        """Invalidate in-flight decisions, then finish old runs before admitting a spawn."""
        self.capability.operations = frozenset()
        self.capability.goals.clear()
        self.pending.clear()
        for dispose in tuple(self.busy.values()):
            dispose()
        self.cognition.shutdown()
        runs = tuple(self.runs.values())
        for run in runs:
            if run.action_started:
                self.cancel(run.ref.run_id)
            else:
                # Do not interrupt an in-progress stop proof with a second cancellation.
                run.cancel_requested = True
        if runs:
            await asyncio.gather(*(run.task for run in runs))

    def _release_confirmed(self):
        # A terminal edge is only an opportunity to read the current owner.
        # Neither the result nor the fact of termination proves a release.
        if not self.busy:
            return False
        released = False
        read = getattr(self.action.world, "confirmed_available", None)
        p = self.capability.perception
        if callable(read) and p.body_available:
            for operation, dispose in tuple(self.busy.items()):
                if read(operation, p.self_id, p.session_id) is True:
                    dispose()
                    released = True
        return released

    def recheck_body_availability(self, ref, epoch):
        """Read current WorldBody availability on an independent terminal edge."""
        p = self.capability.perception
        if (
            self.cognition.stop.is_set() or not p.body_available
            or (ref.self_id, ref.session_id, epoch) != (p.self_id, p.session_id, p.body_epoch)
        ):
            return
        if self._release_confirmed():
            self.pending.set()

    def _watch_busy(self, operation, issued):
        if operation in self.busy:
            return
        if callable(getattr(self.action.world, "confirmed_available", None)):
            # One key per denied operation. No queue, timer, or replay. Body
            # invalidation and shutdown discard these keys even on HOLD.
            self.busy[operation] = lambda: self.busy.pop(operation, None)
            if self._release_confirmed():
                self.pending.set()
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
        if result.evidence is not None:
            detail = dict(detail, native_evidence=result.evidence)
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
        run.entered = True
        ref, skill = run.ref, candidate.skill
        result = Result(ref, None, "CANCELLED")
        child = None
        try:
            if run.cancel_requested or self.cognition.stop.is_set():
                return
            if run.speech is not None:
                async with self.recognition:
                    reply = await self.cognition.reply(run.speech, ref)
                    if self.cognition.stop.is_set() or run.cancel_requested:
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
                if self.cognition.stop.is_set() or run.cancel_requested:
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
                    if picked is not None:
                        self.cognition.latest["run_id"] = pick_ref.run_id
                    if picked is None or picked[1] is None:
                        result = Result(ref, None, "NO_TARGET_SELECTED")
                        return
                    choice_id, concrete = picked
                    skill = concrete.skill
                    if skill not in self.capability.foods() or active_target(
                        self.active(), skill, exclude_run_id=ref.run_id
                    ):
                        result = Result(ref, None, "TARGET_INVALID_OR_DUPLICATE")
                        return
                    child_ref = self._ref()
                    child = self._detail(child_ref, skill, candidate.goal_id, choice_id)
                    child["parent_run_id"] = ref.run_id
                    run.detail["bound_target"] = skill.target
                    self._record(child_ref, "RUN_STARTED", child)
                    self.cognition.latest["applied_run_id"] = child_ref.run_id
            else:
                child_ref = ref
            if self.cognition.stop.is_set() or run.cancel_requested:
                return
            run.action_started = True
            result = await self.action.run(skill, child_ref)
            if run.cancel_requested:
                result = Result(ref, "UNKNOWN", "CANCELLED_AFTER_DISPATCH")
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
                run.detail,
                result,
            )
            self.runs.pop(ref.run_id)
            if run.speech is not None:
                goal = self.capability.goals.get(candidate.goal_id)
                if goal is not None and goal.speech == run.speech:
                    self.capability.goals.pop(candidate.goal_id)
            if result.reason != "BUSY":
                self._release_confirmed()
                self.pending.set()

    def _apply_understanding(self, run, reply):
        run.detail["understanding_update"] = reply.delta_status
        if reply.delta_status != "PROPOSED":
            return
        ref = run.ref
        store = self.cognition.context.state.understanding
        if any(change.epistemic not in CHAT_EPISTEMIC for change in reply.changes):
            run.detail["understanding_update"] = "REJECTED"
            return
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
                        if active_target(self.active(), skill):
                            continue
                        ref = self._ref()
                        detail = self._detail(ref, skill, candidate.goal_id, identifier)
                        if candidate.speech is not None:
                            detail["speech_event"] = candidate.speech.speech.sequence
                        for kind in ("SELECTED", "RUN_STARTED"):
                            self._record(ref, kind, detail)
                        # Still in recognition: exact applied SELECT, not a later history match.
                        self.cognition.latest["run_id"] = ref.run_id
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
