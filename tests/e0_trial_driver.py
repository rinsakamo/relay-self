"""Read-only product instrumentation: exact per-session CHAT audit, CPU or native.

Capture Continuity notifications (not a mutable historical list), and actual
Cognition.decide results. Submit each comment once. Poll closure with a bound;
absence of a decision within that bound is NO_L1, not DEFER.
"""
import asyncio
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from time import monotonic


@dataclass
class Comment:
    session_id: str
    sequence: int
    label: str
    submitted_at: float
    offered: list = field(default_factory=list)
    decisions: list = field(default_factory=list)
    runs: dict = field(default_factory=dict)
    delivery: list = field(default_factory=list)

    def status(self):
        if len(self.runs) > 1:
            return "MULTIPLE_RUNS"
        if self.runs:
            run = next(iter(self.runs.values()))
            terminal = run.get("RUN_ENDED")
            if terminal is None:
                return "NO_TERMINAL"
            reason = terminal.get("reason", "")
            if "CANCEL" in reason:
                return "CANCELLED"
            if any(d["status"] == "TIMEOUT" for d in self.decisions) or "TIMEOUT" in reason:
                return "TIMEOUT"
            if reason == "CHAT_SENT":
                return "SENT" if len(self.delivery) == 1 else "DELIVERY_MISMATCH"
            if terminal.get("outcome") == "FAILED":
                return "FAILED"
            return "TERMINAL_OTHER"
        if any(d["decision"] == "DEFER" for d in self.decisions):
            return "DEFER"
        if not self.offered:
            return "NO_L1"
        if any(d["decision"] == "CHAT" for d in self.decisions):
            return "SELECTED_NO_RUN"
        statuses = {offer["status"] for offer in self.offered}
        if "TIMEOUT" in statuses:
            if any(o["status"] == "TIMEOUT" and o.get("dispatch") != "NOT_DISPATCHED"
                   for o in self.offered):
                return "L1_TIMEOUT"
            return "L1_PRE_DISPATCH_TIMEOUT"
        if "CANCELLED" in statuses:
            return "L1_CANCELLED"
        return "L1_NO_DECISION"

    def row(self):
        return dict(session=self.session_id, sequence=self.sequence, label=self.label,
                    status=self.status(), offers=deepcopy(self.offered),
                    decisions=deepcopy(self.decisions), runs=deepcopy(self.runs),
                    delivery=deepcopy(self.delivery))


class Audit:
    def __init__(self):
        self.comments = {}
        self.issues = []
        self.callbacks = {}
        self._sessions = {}

    def submit(self, session, world, viewer, text, label, **kwargs):
        # comment() is synchronous, so register before the reader gets control.
        sequence = world.comment(viewer, text, **kwargs)
        key = (session.session_id, sequence)
        if key in self.comments:
            raise ValueError(f"repeated comment identity: {key}")
        row = self.comments[key] = Comment(*key, label, monotonic())
        return row

    @staticmethod
    def targets(menu):
        result = {}
        if not isinstance(menu, dict):
            return result
        for label, option in menu.items():
            if not isinstance(option, dict):
                continue
            skill = option.get("skill", {})
            if skill.get("operation") == "CHAT":
                target = skill.get("target")
                if str(target).isdigit():
                    result[label] = int(target)
        return result

    def attach(self, session):
        sid = session.session_id
        if sid in self._sessions:
            raise ValueError("duplicate audit attachment")
        self._sessions[sid] = session
        c = session.execution.cognition
        seen = set()
        offered_ids = set()
        def record(e):
            if e["session_id"] != sid or e["event_type"] not in {"SELECTED", "RUN_STARTED", "RUN_ENDED"}:
                return
            p = e["payload"]
            if p.get("operation") != "CHAT":
                return
            seq, run_id = p.get("speech_event"), p.get("run_id")
            row = self.comments.get((sid, seq))
            if row is None:
                self.issues.append(("unattributed CHAT event", sid, seq, run_id))
                return
            if str(p.get("target")) != str(seq) or not run_id:
                self.issues.append(("invalid CHAT binding", sid, seq, run_id))
                return
            event_id = e["event_id"]
            if event_id in seen:
                return
            seen.add(event_id)
            timeline = row.runs.setdefault(run_id, {})
            if e["event_type"] in timeline:
                self.issues.append(("duplicate CHAT transition", sid, seq, run_id, e["event_type"]))
            timeline[e["event_type"]] = deepcopy(p)
        self.callbacks[sid] = [session.individual.continuity.subscribe(record)]

        original = c.decide
        def capture_decide(prior, result, cancelled):
            view = c.latest
            # No new L1 invocation: do not use a stale previous selection.
            if view is prior:
                return result
            targets = self.targets(view.get("presented"))
            fresh_targets = set()
            for target in set(targets.values()):
                row = self.comments.get((sid, target))
                if row is not None:
                    decision_id = view.get("decision_id")
                    offer = (decision_id, target)
                    if decision_id is not None and offer in offered_ids:
                        self.issues.append(("duplicate offer", sid, target, decision_id))
                    else:
                        offered_ids.add(offer)
                        fresh_targets.add(target)
                        status = view.get("status")
                        if cancelled and status == "INFERENCE":
                            status = "CANCELLED"
                        # Only authoritative evidence warrants certainty about
                        # dispatch. Timeout or cancellation alone is not proof.
                        if view.get("confirmed_pre_post") or view.get("confirmed_pre_dispatch_timeout"):
                            dispatch = "NOT_DISPATCHED"
                        elif (status in {"SELECTED", "DEFER", "INVALID_IDENTIFIER"}
                              or view.get("has_input") or view.get("usage") is not None):
                            dispatch = "DISPATCH_CONFIRMED"
                        else:
                            dispatch = "UNCONFIRMED"
                        row.offered.append(dict(decision_id=decision_id, status=status,
                                                dispatch=dispatch))
            if result is not None:
                identifier, candidate = result
                if candidate is None:
                    if view.get("status") != "DEFER" or view.get("presented", {}).get(identifier) != "DEFER" or view.get("selected") != identifier:
                        self.issues.append(("unmatched DEFER", sid, identifier))
                        return result
                    for target in fresh_targets:
                        row = self.comments.get((sid, target))
                        if row is not None:
                            row.decisions.append(dict(decision="DEFER", status=view.get("status"), acknowledged=bool(view.get("defer_acknowledged"))))
                elif candidate.speech is not None:
                    speech = candidate.speech
                    target = speech.speech.sequence
                    if speech.session_id != sid or targets.get(identifier) != target:
                        self.issues.append(("decision binding mismatch", sid, target, identifier))
                    row = self.comments.get((sid, target))
                    if row is not None and target in fresh_targets:
                        row.decisions.append(dict(decision="CHAT", status=view.get("status")))
            return result
        async def decide(*args, **kwargs):
            prior = c.latest
            result = None
            cancelled = False
            try:
                result = await original(*args, **kwargs)
                return result
            except asyncio.CancelledError:
                cancelled = True
                raise
            finally:
                capture_decide(prior, result, cancelled)
        c.decide = decide
        self.callbacks[sid].append(lambda: setattr(c, 'decide', original))

        original_reply = c.reply
        async def reply(binding, ref, **kwargs):
            try:
                return await original_reply(binding, ref, **kwargs)
            finally:
                row = self.comments.get((sid, binding.speech.sequence))
                view = c.latest_think
                if row is not None and binding.session_id == sid and ref.session_id == sid:
                    if isinstance(view, dict) and view.get("run_id") == ref.run_id:
                        if "TIMEOUT" in str(view.get("status", "")):
                            row.decisions.append(dict(decision="L2", status="TIMEOUT"))
        c.reply = reply
        self.callbacks[sid].append(lambda: setattr(c, 'reply', original_reply))

        # Match delivery by exactly the adapter's immutable binding/ref. A
        # backend's generated text is not proof that a viewer received it.
        world = session.execution.action.world
        original_send = world.send_chat
        async def send(binding, text, ref):
            receipt = await original_send(binding, text, ref)
            seq = binding.speech.sequence
            row = self.comments.get((sid, seq))
            if (row is None or binding.session_id != sid or ref.session_id != sid
                    or ref != receipt.ref or binding != receipt.binding):
                self.issues.append(("delivery binding mismatch", sid, seq))
            elif receipt.status == "SENT":
                # Actual delivery's run must have been started, not merely selected.
                started = row.runs.get(ref.run_id, {}).get("RUN_STARTED")
                if not started or started.get("request_id") != ref.request_id:
                    self.issues.append(("delivery without matching run/request", sid, seq, ref.run_id))
                else:
                    row.delivery.append(dict(run_id=ref.run_id, request_id=ref.request_id, text=text))
            return receipt
        world.send_chat = send
        self.callbacks[sid].append(lambda: setattr(world, 'send_chat', original_send))

    async def wait(self, row, *, seconds=2):
        end = monotonic() + seconds
        while monotonic() < end:
            status = row.status()
            if status in {"SENT", "FAILED", "CANCELLED", "TERMINAL_OTHER", "DEFER", "DELIVERY_MISMATCH", "MULTIPLE_RUNS", "TIMEOUT", "L1_TIMEOUT", "L1_PRE_DISPATCH_TIMEOUT", "L1_CANCELLED"}:
                return row.status()
            await asyncio.sleep(.002)
        return row.status()

    def report(self):
        rows = [r.row() for r in self.comments.values()]
        counts = Counter(row["status"] for row in rows)
        n = len(rows)
        return {"submitted": n, "counts": dict(sorted(counts.items())),
                "fractions": {k: {"count": v, "denominator": n, "fraction": v/n}
                              for k, v in sorted(counts.items())},
                "issues": self.issues, "rows": rows}

    def detach(self, session_id=None):
        sessions = list(self.callbacks) if session_id is None else [session_id]
        for sid in sessions:
            for callback in reversed(self.callbacks.pop(sid, ())):
                callback()
            self._sessions.pop(sid, None)
