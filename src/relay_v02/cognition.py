"""Single inference-slot lifecycle, budgets, structured outputs and confirmed retirement."""

import asyncio
import json
import logging
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import asdict
from uuid import uuid4

from . import dev_trace as trace
from .area_exploration import IDLE_VIEW
from .budget import CognitionBudgets, QuestionDepth, RequestBudget, ThinkInputBudget
from .observations import OPTIONAL, REQUIRED
from .plugins import ContextOverflow, PreDispatchContextOverflow, PreparationOutage
from .schema import CURIOSITY_GOAL, THINK_PRE_DISPATCH_TIMEOUT, THINK_REBUILD_DEADLINE
from .think import ReplyResult, parse_dream, parse_imagine, parse_question, parse_reply


class BackendStopUnknown(RuntimeError):
    """Normal Runtime fault: this Cognition cannot reuse the slot."""


def _discard_reply(reply):
    if not reply.cancelled():
        reply.exception()


class Cognition:
    def __init__(self, context, backend, stop):
        self.context = context
        self.backend = backend
        self.context.capability.question_enabled = callable(getattr(backend, "begin_question", None))
        self.context.capability.imagine_enabled = callable(getattr(backend, "begin_imagine", None))
        self.context.capability.dream_enabled = callable(getattr(backend, "begin_dream", None))
        self.slot = asyncio.Lock()
        self.max_chars = 4096
        self.latest = None
        self.decision_status = "NOT_STARTED"
        self.latest_think = None
        self.dev_prompts = False
        self.mock_fixture = False
        self._inputs = {}
        self.max_wait_time = 5
        self.wait_timeouts = 0
        self.on_backend_outage = None
        self._recovered_without_reply = False
        self.phase = "IDLE"
        self.inference_timeout = 5
        self.question_inference_timeout = QuestionDepth.LOW.limits[2]
        self.stop_timeout = 5
        self.stop = stop
        self._reusable = True
        self._backend_ready = True
        self._budget = None
        self._waiting = None
        self._failed_decision = None
        self._recoverable_decision = None
        self.context.select_input_limit = self.select_input_limit
        self.context.think_input_limit = self.think_input_limit
        self.context.question_input_limit = self.question_input_limit
        self.context.structured_question_input_limit = self.structured_question_input_limit

    def decision_choices(self, choices):
        return self.context.decision_choices(choices)

    def _decision_situation(self, choices):
        cap = self.context.capability
        p = cap.perception
        rows = tuple(c for c in choices if c is not None)
        # Quantity changes are real evidence even when the same Skill still fits.
        facts = tuple(p.get(*field).state.value for name, field in
                      (*REQUIRED.items(), *OPTIONAL.items())
                      if name not in ("step_target", "hostile_since"))
        return (p.body_epoch, cap.motive_scope(), self.decision_choices(rows),
                tuple(c.score for c in rows), facts, self.context._appraisal_projection(rows))

    def note_decision_opportunity(self, choices=None):
        """Retire an old failure bound only after a material opportunity changes.

        Observation alone never opens SELECT here. The existing Context edge
        must still offer a fresh ordinary choice. An empty fit is meaningful:
        candidates may disappear without themselves causing an inference.
        """
        if self._failed_decision is None or self.stop.is_set() or not self._reusable:
            return
        if choices is None:
            choices = self.context.presentable()
        if self._decision_situation(choices) != self._failed_decision:
            self._failed_decision = None

    def recover_decision(self, pending):
        """One new ordinary SELECT after a reusable, unusable reply; no replay."""
        situation, self._recoverable_decision = self._recoverable_decision, None
        if (situation is None or self.stop.is_set() or not self._reusable
                or not self._backend_ready or not self.context.capability.perception.cognitive_available):
            return
        choices = self.context.presentable()
        current = self._decision_situation(choices)
        if current != situation:
            # The old reply failed after its opportunity changed. Do not spend
            # the new opportunity's failure bound on that stale response.
            self.note_decision_opportunity(choices)
            if choices:
                pending.set()
            return
        if situation == self._failed_decision:
            return
        self._failed_decision = situation
        if choices:
            pending.set()

    def select_input_limit(self):
        return self._budget.select.max_input_chars if self._budget else self.max_chars

    def think_input_limit(self):
        return self._budget.think.max_input_chars if self._budget else self.max_chars

    def question_input_limit(self):
        return self._budget.question_limit.max_input_chars if self._budget else self.max_chars

    def structured_question_input_limit(self):
        return (self._budget.question_bound(structured=True).max_input_chars
                if self._budget else self.max_chars)

    def _question_request_budget(self, depth, *, structured=False):
        if self._budget is not None:
            bound = self._budget.question_bound(structured=structured)
        else:
            tokens, seconds = QuestionDepth.LOW.output_limits(structured=structured)
            bound = RequestBudget(self.max_chars, tokens,
                                  seconds if structured else self.question_inference_timeout)
        return bound.for_question(depth, structured=structured)

    @property
    def budgets(self) -> CognitionBudgets | None:
        return self._budget

    def configure_budgets(self, budget: CognitionBudgets):
        """Bind an explicit resolved budget before this Session starts inference."""
        if self._budget is not None or self.latest is not None or self.slot.locked():
            raise RuntimeError("cognition budget is fixed for this Session")
        if not isinstance(budget, CognitionBudgets):
            raise ValueError("expected resolved cognition budgets")
        self._budget = budget
        self.context.capability.question_budget = budget.question_limit

    @asynccontextmanager
    async def acquired_slot(self):
        """Bound queue time independently of inference; never unlock another owner."""
        try:
            async with asyncio.timeout(self.max_wait_time):
                await self.slot.acquire()
        except TimeoutError:
            self.wait_timeouts += 1
            yield False
            return
        try:
            yield True
        finally:
            self.slot.release()

    def backend_unavailable(self):
        """Record an explicitly reported idle outage; never downgrade STOP_UNKNOWN."""
        if self.stop.is_set() or self.slot.locked() or not self._reusable:
            return False
        if not self._backend_ready:
            return False
        self._backend_ready = False
        return True

    async def verify_backend_recovery(self):
        """Called on Runtime's existing recovery path, never from a decision or timer."""
        async with self.slot:
            if self.stop.is_set() or not self._reusable or self._backend_ready:
                return False
            try:
                async with asyncio.timeout(5):
                    await self.backend.connect()
            except TimeoutError as exc:
                raise PreparationOutage("backend availability check timed out") from exc
            if self.stop.is_set():
                return False
            self._backend_ready = True
            self.context.request_decision()
            return True

    def release_inputs(self):
        self.dev_prompts = self.mock_fixture = False
        self._inputs.clear()
        for view in (self.latest, self.latest_think):
            if view:
                view["has_input"] = False

    def inspected_input(self, decision):
        """At most one exact request per level, never substituted with a newer one."""
        if self.stop.is_set():
            return None
        if decision is True and self.mock_fixture:
            # Legacy synthetic A4 inspection; never a real Backend or body.
            if self.latest and "mock" in self._inputs:
                return {"latest": dict(self.latest, prompt=self._inputs["mock"])}
        for level, view in (("L1", self.latest), ("L2", self.latest_think)):
            stored = self._inputs.get(level)
            if stored and view and stored[0] == decision == view.get("decision_id"):
                messages = [dict(role=r, content=c) for r, c in stored[1]]
                return dict(decision_id=decision, level=level, messages=messages)
        return None

    def shutdown(self):
        self.release_inputs()
        if self._waiting is not None:
            # Invalidate the caller's wait, not the backend work or its stop evidence.
            self._waiting.cancel()

    async def _confirm_stop(self, request, view, reason, inference_deadline):
        self.phase = view["status"] = "STOPPING"
        # Latch before awaiting: an error or another cancellation cannot make the slot usable.
        self._reusable = False
        request.reply.add_done_callback(_discard_reply)
        # A non-cancellable dispatched request still owns its original
        # inference allowance. Invalidate its result immediately, but drain
        # that same handle through its original deadline plus the existing
        # confirmation window. Cancel-capable/unsent handles need only the
        # ordinary confirmation window. Neither a second cancellation nor
        # another observation may renew this absolute cutoff.
        now = asyncio.get_running_loop().time()
        drain_pending = getattr(request, "drain_pending", False) is True
        proof_deadline = (max(now, inference_deadline) if drain_pending else now) + self.stop_timeout

        async def prove():
            async with asyncio.timeout_at(proof_deadline) as budget:
                stopped = await request.stop()
            return stopped is True and not budget.expired()

        # Own one bounded proof independently of the caller's cancellation.
        # A reader fault or shutdown can cancel this worker again after its
        # reply was already invalidated. Join the same proof before exposing
        # the slot; cancellation never authorizes another backend request.
        proof = asyncio.create_task(prove())
        caller_cancelled = False
        while not proof.done():
            try:
                await asyncio.shield(proof)
            except asyncio.CancelledError:
                caller_cancelled = True
            except Exception:
                break  # The exact failure is read below, never retried.
        def record(confirmed, failure=None):
            trace.emit("cognition.stop_confirmation", decision_id=view.get("decision_id"),
                       profile=view.get("profile"), confirmed=confirmed,
                       caller_cancelled=caller_cancelled, failure_type=failure,
                       drain_pending=drain_pending, proof_budget_ms=round((proof_deadline - now) * 1000, 2))

        try:
            stopped = proof.result()
        except (Exception, asyncio.CancelledError) as exc:
            view["status"] = "STOP_UNKNOWN"
            record(False, type(exc).__name__)
            raise BackendStopUnknown("Inference stop was not confirmed") from exc
        if stopped is not True:
            view["status"] = "STOP_UNKNOWN"
            record(False, "UNCONFIRMED")
            raise BackendStopUnknown("Inference stop was not confirmed")
        view["status"] = reason
        self._reusable = True
        record(True)
        if caller_cancelled:
            raise asyncio.CancelledError

    def _rebuild_remaining(self, view, epoch, deadline):
        """Only a proven unsubmitted request may reuse its original slot and time."""
        body = self.context.capability.perception
        if (
            view.get("confirmed_pre_post") and self._reusable and self._backend_ready
            and not self.stop.is_set() and epoch == body.body_epoch
            and (body.cognitive_available if view.get("profile") in {"DECISION", "THINK_REPLY"}
                 else body.body_available)
        ):
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining > 0:
                return remaining
        return None

    async def _infer(self, begin, view, *, timeout=None, budget=None, deadline=None):
        loop = asyncio.get_running_loop()
        body = self.context.capability.perception
        epoch = body.body_epoch
        self.phase = "INFERENCE"
        level = "L1" if view is self.latest else "L2"
        self._inputs.pop(level, None)
        view.setdefault("decision_id", uuid4().hex)
        view["has_input"] = False
        if budget is not None:
            view["budget"] = asdict(budget)
        submitted = []
        started = loop.time()
        try:
            with trace.scope(
                phase="runtime", decision_id=view["decision_id"],
                profile=view.get("profile"), run_id=view.get("run_id"),
            ):
                if trace.active():
                    trace.emit("cognition.begin", compile_seq=view.get("input_sequence"),
                               budget=view.get("budget"))
                if deadline is not None and loop.time() >= deadline:
                    view["status"] = THINK_REBUILD_DEADLINE
                    return None
                request = begin()
        except Exception:
            view["status"] = "ERROR"
            raise
        if self.dev_prompts and hasattr(request, "on_submission"):
            request.on_submission = submitted.append
        waiting = self._waiting = asyncio.shield(request.reply)
        inference_deadline = (deadline if deadline is not None else
                              loop.time() + (self.inference_timeout if timeout is None else timeout))
        try:
            try:
                async with asyncio.timeout_at(inference_deadline):
                    answer = await waiting
            finally:
                self._waiting = None
                view["inference_ms"] = round((loop.time() - started) * 1000, 2)
        except ContextOverflow as error:
            await self._confirm_stop(request, view, "CONTEXT_OVERFLOW", inference_deadline)
            if isinstance(error, PreDispatchContextOverflow):
                view["confirmed_pre_post"] = True
            return None
        except PreparationOutage:
            await self._confirm_stop(request, view, "UNAVAILABLE", inference_deadline)
            self._backend_ready = False
            # One verified readiness edge, never an unbounded recompile/retry loop.
            if self.on_backend_outage is None or self._recovered_without_reply:
                raise
            if not self.stop.is_set():
                self._recovered_without_reply = True
                self.on_backend_outage()
            return None
        except TimeoutError:
            await self._confirm_stop(request, view, "TIMEOUT", inference_deadline)
            # An idle slot alone does not prove generation was never sent.
            # Only the stopped handle's own explicit pre-dispatch fence does.
            if getattr(request, "stopped_before_dispatch", False) is True:
                view["confirmed_pre_dispatch_timeout"] = True
            logging.warning("Inference timed out")
            return None
        except asyncio.CancelledError:
            caller_cancelled = asyncio.current_task().cancelling()
            closing = self.stop.is_set() or epoch != body.body_epoch
            if caller_cancelled or closing:
                await self._confirm_stop(request, view, "CANCELLED", inference_deadline)
                if caller_cancelled:
                    raise
                return None
            await self._confirm_stop(request, view, "ERROR", inference_deadline)
            raise ConnectionError("Inference reply cancelled by backend") from None
        except Exception:
            await self._confirm_stop(request, view, "ERROR", inference_deadline)
            raise
        if self.stop.is_set() or epoch != body.body_epoch:
            view["status"] = "CANCELLED"
            return None
        self._recovered_without_reply = False
        usage = getattr(request, "usage", None)
        if usage is not None:
            view["usage"] = asdict(usage)
            if (
                self.dev_prompts and len(submitted) == 1 and getattr(request, "confirmed", None) is True
                and view is (self.latest if level == "L1" else self.latest_think)
            ):
                self._inputs[level] = (view["decision_id"], submitted[0])
                view["has_input"] = True
        return answer

    async def reply(self, binding, ref, *, candidate=None, on_unfit=lambda *_: None,
                    talk_prior=(), talk_remaining=None, talk_recall=None):
        return await self._think(
            getattr(self.backend, "begin_reply", None), parse_reply, "THINK_REPLY", ref,
            lambda limit, **shape: self.context.compile_reply(binding, ref, limit, **shape,
                talk_prior=talk_prior, talk_remaining=talk_remaining, talk_recall=talk_recall),
            lambda _: binding.speech.sequence, candidate=candidate, on_unfit=on_unfit,
        )

    async def question(self, candidate, ref, *, on_admit=lambda: None, binding=None,
                       on_unfit=lambda *_: None):
        cap = self.context.capability
        if cap.bound_question_goal(candidate, binding) is None:
            return None

        def admit():
            # Re-read the selected subject's evidence, not the latest candidate.
            if self.stop.is_set() or cap.bound_question_goal(candidate, binding) is None:
                return False
            on_admit()
            return True

        def begin(request, **budget):
            return self.backend.begin_question(request, admit=admit, **budget)

        return await self._think(
            begin, parse_question, "THINK_QUESTION", ref,
            lambda limit, **shape: self.context.compile_question(
                candidate, ref, limit, binding, **shape,
            ),
            lambda request: request.input_sequence, question_depth=candidate.question_depth,
            candidate=candidate, binding=binding, on_unfit=on_unfit,
        )

    async def imagine(self, candidate, ref, *, on_admit=lambda: None, on_unfit=lambda *_: None):
        def admit():
            if self.stop.is_set() or self.context.current_imagine(candidate) is None:
                return False
            on_admit()
            return True

        return await self._think(
            lambda request, **budget: self.backend.begin_imagine(request, admit=admit, **budget),
            parse_imagine, "THINK_IMAGINE", ref,
            lambda limit, **shape: self.context.compile_imagine(candidate, ref, limit, **shape),
            lambda request: request.input_sequence, candidate=candidate, on_unfit=on_unfit,
        )

    async def dream(self, candidate, ref, started, *, on_unfit=lambda *_: None):
        def admit():
            # Template and token preparation can outlast the rest. The Adapter
            # calls this on the event loop immediately before dispatch.
            current = self.context.capability.dream()
            if self.stop.is_set() or current is None or current.skill != candidate.skill:
                return False
            return started()

        return await self._think(
            lambda request, **budget: self.backend.begin_dream(request, admit=admit, **budget),
            parse_dream, "DREAM", ref,
            lambda limit, **shape: self.context.compile_dream(candidate, ref, limit, **shape),
            lambda request: request.input_sequence, candidate=candidate, on_unfit=on_unfit,
        )

    async def _think(
        self, begin, parse, profile, ref, compile_input, input_sequence, *, question_depth=None,
        candidate=None, binding=None, on_unfit=lambda *_: None,
    ):
        # L2 profiles share SELECT's slot and stop proof. Compile only after admission.
        body = self.context.capability.perception
        epoch = body.body_epoch
        loop = asyncio.get_running_loop()
        view = None
        async with self.acquired_slot() as acquired:
            if (not acquired or epoch != body.body_epoch
                    or not (body.cognitive_available if profile == "THINK_REPLY" else body.body_available)):
                trace.emit("cognition.blocked", profile=profile, run_id=ref.run_id,
                           reason="THINK_SLOT_OR_BODY_UNAVAILABLE", sequence=body.sequence)
                return None
            try:
                if not self._reusable:
                    raise BackendStopUnknown("THINK slot is not reusable")
                if self.stop.is_set() or not self._backend_ready or not callable(begin):
                    return None
                budget = self._budget.think if self._budget else None
                depth = QuestionDepth.LOW if profile == "THINK_IMAGINE" else question_depth
                if profile == "THINK_QUESTION":
                    data = self.context._required_think(candidate, binding)
                    budget = self._question_request_budget(
                        depth, structured=self.context.structured_question_data(data),
                    )
                elif depth is not None:
                    if budget is None:
                        budget = RequestBudget(
                            self.max_chars, QuestionDepth.LOW.limits[1], self.question_inference_timeout,
                        )
                    budget = budget.for_question(depth)
                max_chars = budget.max_input_chars if budget else self.max_chars
                timeout = budget.max_inference_time if budget else None
                deadline = None
                for minimum in (False, True):
                    if minimum and self._rebuild_remaining(view, epoch, deadline) is None:
                        break
                    try:
                        request = compile_input(max_chars, minimum=True) if minimum else compile_input(max_chars)
                        if request is not None and profile == "THINK_QUESTION":
                            # Optional review aliases may fit (or be omitted)
                            # only after compiling. Reserve the envelope for
                            # the actual typed request, never for a guess.
                            budget = self._question_request_budget(
                                depth, structured=request.structured_output,
                            )
                            if len(request.prompt) > budget.max_input_chars:
                                max_chars = min(max_chars, budget.max_input_chars)
                                request = (compile_input(max_chars, minimum=True) if minimum
                                           else compile_input(max_chars))
                                if request is not None:
                                    budget = self._question_request_budget(
                                        depth, structured=request.structured_output,
                                    )
                                    if len(request.prompt) > budget.max_input_chars:
                                        raise ThinkInputBudget
                            timeout = budget.max_inference_time
                    except ThinkInputBudget:
                        on_unfit()
                        trace.emit("context.blocked", profile=profile, run_id=ref.run_id,
                                   reason="THINK_INPUT_BUDGET", compile_seq=body.sequence)
                        return None
                    if request is None:
                        trace.emit("context.blocked", profile=profile, run_id=ref.run_id,
                                   reason="THINK_INPUT_UNAVAILABLE", compile_seq=body.sequence)
                        return None
                    if minimum:
                        if self._rebuild_remaining(view, epoch, deadline) is None:
                            break
                        self._trace_think_result(view)
                    rejection = (self.context.think_rejection(candidate, binding=binding)
                                 if candidate is not None else None)
                    view = self.latest_think = {
                        "profile": profile,
                        "status": "INFERENCE",
                        "characters": len(request.prompt),
                        "run_id": ref.run_id,
                        "input_sequence": input_sequence(request),
                    }
                    if trace.active():
                        view["decision_id"] = uuid4().hex
                        trace.emit("context.result", decision_id=view["decision_id"], profile=profile,
                                   run_id=ref.run_id, compile_seq=view["input_sequence"],
                                   typed_input=request, sensitive=True)
                    if question_depth is not None:
                        view["question_depth"] = question_depth.value
                    if not minimum:
                        deadline = loop.time() + (
                            timeout if timeout is not None else self.inference_timeout
                        )
                    kwargs = {"max_tokens": budget.max_output_tokens} if budget else {}
                    raw = await self._infer(
                        lambda: begin(request, **kwargs), view, timeout=timeout, budget=budget,
                        deadline=(min(deadline, loop.time() + timeout)
                                  if minimum and timeout is not None else deadline if minimum else None),
                    )
                    if view["status"] == THINK_REBUILD_DEADLINE:
                        break
                    if view.get("confirmed_pre_dispatch_timeout"):
                        if not self.stop.is_set() and epoch == body.body_epoch and (body.cognitive_available if profile == "THINK_REPLY" else body.body_available):
                            # Suppress only this unchanged request premise. The
                            # deadline expired, so no smaller request or automatic
                            # replay is attempted. Ordinary SELECT can try others.
                            self.context.reject_adapter_input(candidate, rejection)
                            on_unfit(THINK_PRE_DISPATCH_TIMEOUT)
                        return None
                    if view.get("confirmed_pre_post"):
                        if not minimum and self.context.think_has_optional(request):
                            continue
                        if not self.stop.is_set() and epoch == body.body_epoch and (body.cognitive_available if profile == "THINK_REPLY" else body.body_available):
                            self.context.reject_adapter_input(candidate, rejection)
                            on_unfit()
                        return None
                    result = parse(request, raw)
                    if view["status"] == "INFERENCE":
                        view["status"] = "VALID" if result is not None else "INVALID"
                        if result is None and raw and profile == "DREAM" and request.dialogue_ref is not None:
                            # The backend settled a malformed result, unlike
                            # timeout/cancellation/pre-dispatch rejection.
                            # Keep the exact original pending but let another
                            # source use a later real REST/SLEEP opening.
                            defer = getattr(self.context.capability.memory, "defer_invalid_dream_dialogue", None)
                            if callable(defer):
                                try:
                                    defer(request.dialogue_ref)
                                except (sqlite3.Error, ValueError):
                                    logging.warning("Viewer DREAM rotation unavailable")
                    if result is not None:
                        if isinstance(result, ReplyResult) and result.shared_utterance is not None:
                            # Operator-side inspection only. This proposal is
                            # neither a delivery receipt nor new experience.
                            view["reply_audit"] = result.shared_utterance.audit_view()
                            if request.shared_relationship is not None:
                                view["reply_audit"]["relationship_evidence"] = request.shared_relationship.view()
                        trace.emit("cognition.parsed", decision_id=view["decision_id"], profile=profile,
                                   run_id=ref.run_id, typed_result=result, sensitive=True)
                    return result
                if not self.stop.is_set() and epoch == body.body_epoch and (body.cognitive_available if profile == "THINK_REPLY" else body.body_available):
                    # The smaller prompt never reached capacity checking. Pass
                    # the unsent premise to terminal selection; it may expose a
                    # different fitted candidate without retrying this request.
                    on_unfit(THINK_REBUILD_DEADLINE, rejection)
                return None
            finally:
                if view is not None:
                    self._trace_think_result(view)
                self.phase = "IDLE" if self._reusable else "STOP_UNKNOWN"

    @staticmethod
    def _trace_think_result(view):
        trace.emit("cognition.result", profile=view["profile"], run_id=view["run_id"],
                   decision_id=view.get("decision_id"), status=view["status"],
                   inference_ms=view.get("inference_ms"))

    async def decide(self, pending=None, *, pick=None, retry_from=None):
        loop = asyncio.get_running_loop()
        requested = loop.time()
        ident = uuid4().hex if trace.active() else None
        profile = "PICK" if pick is not None else "DECISION"
        view = None
        chosen_skill = None
        idle_generation = None
        idle_keys = ()
        cap = self.context.capability
        idle = cap.idle_view if pick is None else None
        if pick is None:
            self.idle_presentation = None
            self._recoverable_decision = None
        body = cap.perception
        epoch = body.body_epoch
        self.decision_status = "WAIT_SLOT"
        if pending is not None:
            pending.clear()  # Consume only the initiating edge, before any slot wait.
        async with self.acquired_slot() as acquired:
            if epoch != body.body_epoch:
                self.decision_status = "BODY_EPOCH_CHANGED"
                trace.emit("cognition.blocked", decision_id=ident, profile=profile,
                           reason="BODY_EPOCH_CHANGED", sequence=body.sequence)
                return None  # Do not consume a newly restored body's notification.
            if not acquired or not (body.cognitive_available if pick is None else body.body_available):
                self.decision_status = "SLOT_TIMEOUT" if not acquired else "BODY_UNAVAILABLE"
                trace.emit("cognition.blocked", decision_id=ident, profile=profile,
                           reason="SLOT_TIMEOUT" if not acquired else "BODY_UNAVAILABLE",
                           sequence=body.sequence)
                return None
            try:
                if not self._reusable:
                    self.decision_status = "STOP_UNKNOWN"
                    raise BackendStopUnknown("SELECT slot is not reusable")
                if self.stop.is_set():
                    return None
                waited = loop.time() - requested
                if not self._backend_ready:
                    self.decision_status = "BACKEND_UNAVAILABLE"
                    trace.emit("cognition.blocked", decision_id=ident, profile=profile,
                               reason="BACKEND_UNAVAILABLE", sequence=body.sequence)
                    return None
                budget = self._budget.select if self._budget else None
                max_chars = self.select_input_limit()
                if pending is not None:
                    pending.clear()  # This compile includes all observations seen during the wait.
                rejected = None
                deadline = None
                for minimum in (False, True):
                    if minimum and self._rebuild_remaining(view, epoch, deadline) is None:
                        return None
                    self.phase = "COMPILE"
                    self.decision_status = "COMPILE"
                    with trace.scope(decision_id=ident, profile=profile):
                        compiled = self.context.compile(
                            max_chars, pick, retry_from=retry_from, minimum=minimum,
                        )
                    if compiled is None:
                        self.decision_status = (
                            getattr(self.context, "decision_screens", {}).get("compile", {}).get("reason", "INPUT_NOT_FIT")
                            if pick is None else "INPUT_NOT_FIT")
                        if not minimum and pick is None:
                            self.context.note_decision_offer({})
                        return None
                    prompt, options, extracted = compiled
                    if minimum:
                        if prompt == rejected or loop.time() >= deadline:
                            return None  # Rechecking identical rejected input serves no purpose.
                        self._trace_select_result(view)
                        if pending is not None:
                            pending.clear()  # The proven-unsubmitted view was replaced, not issued.
                    presented_novelty = (
                        self.context.note_decision_offer(options) if pick is None else None
                    )
                    novelty_scope = cap.motive_scope() if presented_novelty is not None else None
                    situation = self._decision_situation(options.values()) if pick is None else None
                    deferred_offer = self.context.deferred_offer(options) if pick is None else None
                    motive_presentation = self.context.motive_presentation(options) if pick is None else None
                    if idle is not None:
                        idle_generation = idle.generation
                        rows = [c for c in options.values() if c is not None]
                        idle_keys = tuple(
                            cap.idle_key(c.skill.operation, c.skill.target, c.goal_id)
                            for c in rows if cap.idle_deferrable(c)
                        )
                        if any(c.action_motive == IDLE_VIEW for c in rows):
                            self.idle_presentation = idle_generation
                    presented = json.loads(prompt)
                    view = {
                        "profile": presented["profile"],
                        "candidates": extracted,
                        "presented": presented["options"],
                        "basis": presented["current"],
                        "selected": None,
                        "status": "INFERENCE",
                        "characters": len(prompt),
                        "wait_ms": round(waited * 1000, 2),
                        "input_sequence": body.sequence,
                    }
                    if ident is not None:
                        view["decision_id"] = ident
                        trace.emit(
                            "context.result", decision_id=ident, profile=profile,
                            compile_seq=view["input_sequence"],
                            candidates=[c.skill.skill_id for c in options.values() if c is not None],
                            presented=presented["options"], basis=presented["current"],
                            look_seq=presented.get("recent_look", {}).get("sample_sequence"),
                            sensitive=True,
                            **({"goals": presented["goals"]} if "goals" in presented else {}),
                        )
                    if self.mock_fixture:
                        self._inputs["mock"] = prompt
                    self.latest = view
                    self.decision_status = "INFERENCE"
                    if minimum:
                        timeout = max(0, deadline - loop.time())
                    else:
                        timeout = budget.max_inference_time if budget else None
                        deadline = loop.time() + (timeout if timeout is not None else self.inference_timeout)
                    answer = await self._infer(
                        lambda: self.backend.begin_select(prompt, tuple(options)),
                        view, timeout=timeout, budget=budget,
                    )
                    if view.get("confirmed_pre_post") and not minimum:
                        # _infer already confirmed stop and proved generation
                        # never began; preserve the same single owner/deadline.
                        rejected = prompt
                        self.idle_presentation = None
                        ident = uuid4().hex if ident is not None else None
                        continue
                    if view["status"] != "INFERENCE":
                        if (view["status"] == "TIMEOUT" and situation is not None and not minimum
                                and self._reusable and epoch == body.body_epoch):
                            self._recoverable_decision = situation
                        if view.get("confirmed_pre_post"):
                            self.idle_presentation = None
                        return None
                    if type(answer) is not str or answer not in options:
                        view["status"] = "INVALID_IDENTIFIER"
                        logging.warning("Invalid SELECT identifier")
                        if situation is not None and not minimum and epoch == body.body_epoch:
                            self._recoverable_decision = situation
                        return None
                    if situation is not None:
                        self._failed_decision = None
                    current_scope = cap.motive_scope() if novelty_scope is not None else None
                    selected = options[answer]
                    stale_interest = (
                        selected is not None and selected.goal_id == CURIOSITY_GOAL
                        and cap.current_question(selected) is None
                    )
                    if (not stale_interest and presented_novelty is not None and cap.exploration is not None
                            and epoch == body.body_epoch and body.body_available
                            and (current_scope is None or novelty_scope == current_scope)):
                        # A valid answer (including DEFER/another action)
                        # acknowledges the actual options, but a selected stale
                        # QUESTION did not get its chance to run. It cannot
                        # consume a newer opening. No acknowledgement on
                        # timeout, pick or unsubmitted view.
                        cap.acknowledge_novelty(presented_novelty)
                    if pick is None:
                        self.context.note_question_selected(options[answer])
                        if epoch == body.body_epoch and not self.stop.is_set():
                            self.context.acknowledge_motive_presentation(motive_presentation)
                    view["selected"] = answer
                    view["status"] = "SELECTED" if options[answer] else "DEFER"
                    if view["status"] == "DEFER" and idle is not None:
                        idle.defer(idle_generation, idle_keys)
                    if (view["status"] == "DEFER" and deferred_offer is not None
                            and epoch == body.body_epoch and body.cognitive_available and not self.stop.is_set()):
                        view["defer_acknowledged"] = self.context.note_defer(deferred_offer)
                    chosen_skill = options[answer].skill.skill_id if options[answer] else "DEFER"
                    return answer, options[answer]
            finally:
                if view is not None:
                    if self.decision_status == "INFERENCE":
                        self.decision_status = view["status"]
                    self._trace_select_result(view, chosen_skill)
                self.phase = "IDLE" if self._reusable else "STOP_UNKNOWN"

    @staticmethod
    def _trace_select_result(view, chosen=None):
        trace.emit("cognition.result", profile=view["profile"], decision_id=view.get("decision_id"),
                   status=view["status"], selected=view["selected"], selected_skill=chosen,
                   inference_ms=view.get("inference_ms"))
