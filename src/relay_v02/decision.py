"""Fixed A2 schemas, registered DIRECT skills and bounded L1 context."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from string import ascii_uppercase
from uuid import uuid4

from .budget import CognitionBudgets
from .chat import SpeechBinding
from .observations import OPTIONAL, REQUIRED, operation_ready
from .plugins import ContextOverflow, PreparationOutage
from .think import ReplyInput, parse_reply

CHAT_GOAL = "communication:RESPOND:self"
THREAT_GOAL = "threat:AVOID:self"
THREAT_SIGNALS = ("Threat", "HostileInReach", "HostileEntity", "HostileSeenSince")


def rest_site_ready(p):
    threat = p.get("Threat")
    return (
        p.get("Stationary").state.value == 1
        and p.get("Resting").state.value != 1
        and (threat.frame is None or threat.state.value == 0)
    )


def adjacent_target(p):
    """A single current, jointly witnessed front cell, never a home or a direction input."""
    facts = tuple(p.get(k) for k in ("StepTarget", "StepOpen", "AtStep", "NearbyReady"))
    if not all(f.frame is not None and f.frame.sequence == p.body_sequence for f in facts):
        return None
    source, offered, arrived, nearby = (f.state.value for f in facts)
    if (
        p.operation_ready("MOVE") and offered == nearby == 1 and arrived == 0
        and source is not None and max(1, p.body_since) <= source <= p.body_sequence
    ):
        return f"step:{source}"
    return None


def hostile_target(p):
    """Only the jointly observed NPC, never a bare ID or the sender of a chat."""
    facts = tuple(p.get(k) for k in THREAT_SIGNALS)
    if not all(f.frame is not None and f.frame.sequence == p.body_sequence for f in facts):
        return None
    threat, reach, entity, since = (f.state.value for f in facts)
    if (
        p.operation_ready("ATTACK")
        and threat == reach == 1
        and entity is not None
        and since is not None
        and p.body_since <= since <= p.body_sequence
    ):
        return f"{entity}:{since}"
    return None


@dataclass(frozen=True)
class Goal:
    goal_id: str
    strength: float
    description: str
    sequence: int
    speech: SpeechBinding | None = None

    def view(self):
        return dict(
            goal_id=self.goal_id,
            strength=self.strength,
            description=self.description,
            sequence=self.sequence,
        )


class Schema:
    # Body meters in this CPU scenario are full at 20.
    rules = {
        "BodyHunger": ("hunger:SATISFY_HUNGER:self", "空腹を解消したい"),
        "BodyHealth": ("recovery:RECOVER:self", "回復したい"),
        "ReturnMargin": ("route:RETURN:self", "帰路の余裕を確保したい"),
        "StepOpen": ("exploration:INSPECT:self", "目の前の足場に立って確かめたい"),
    }

    def __init__(self, replace):
        self.replace = replace

    def observe(self, observation):
        state = observation.state
        if state.subject != "self":
            return
        key, description = self.rules[state.type]
        if state.type == "StepOpen":
            strength = 0.2 if state.value == 1 else 0.0
            self.replace(Goal(key, strength, description, observation.frame.sequence))
            return
        if state.value is None:
            return
        strength = (20 - state.value) / 20
        if state.type == "ReturnMargin":
            strength = 1.0 if state.value < 5 else 0.0
        self.replace(Goal(key, strength, description, observation.frame.sequence))

    def observe_speech(self, frame, notify):
        for speech in frame.speech:
            if speech.speaker == frame.self_id or speech.route is None:
                continue
            # Minimal detector only: no text is interpreted as an instruction or identity.
            question = speech.text.rstrip().endswith(("?", "？"))
            label = "質問への応答を検討" if question else "発話への応答を検討"
            binding = SpeechBinding(frame.session_id, speech)
            self.replace(Goal(CHAT_GOAL, 0.5 if question else 0.3, label, frame.sequence, binding))
            notify()


@dataclass(frozen=True)
class Skill:
    skill_id: str
    operation: str
    meter: str
    target: str
    version: int = 1
    profile: str = "DIRECT"

    def evidence_fields(self):
        """Result witnesses are independent of the Goal's selection premises."""
        if self.operation == "MOVE" and self.meter == "StepOpen":
            return (("AtStep", "self"), ("StepTarget", "self"), ("StepOpen", "self"))
        return {
            "EAT": ((self.meter, "self"), ("Inventory", self.target)),
            "REST": ((self.meter, "self"), ("Stationary", "self")),
            "BRACE": (("Threat", "self"),),
            "MOVE": (("AtShelter", "self"),),
            "ATTACK": (
                ("HostileEntity", "self"),
                ("HostileSeenSince", "self"),
                ("HostileInReach", "self"),
            ),
        }[self.operation]


# Single inventory slot, bound to bread. REST uses the mock body's rest operation.
EAT = Skill("EAT", "EAT", "BodyHunger", "bread")
FOOD = replace(EAT, skill_id="EAT_FOOD", target="Food", profile="ROUTINE")
BRACE = Skill("BRACE", "BRACE", "Threat", "self")
SKILLS = (
    EAT,
    Skill("REST", "REST", "BodyHealth", "self"),
    Skill("MOVE", "MOVE", "ReturnMargin", "shelter"),
)


def attack_skill(target):
    return Skill("ATTACK", "ATTACK", "HostileEntity", target)


@dataclass(frozen=True)
class Candidate:
    skill: Skill
    goal_id: str
    score: float
    speech: SpeechBinding | None = None

    def view(self):
        return dict(skill=asdict(self.skill), goal_id=self.goal_id, score=self.score)


def active_target(runs, skill, *, exclude_run_id=None):
    """Match the selected target or an already-bound PICK target."""
    return any(
        (exclude_run_id is None or run.get("run_id") != exclude_run_id)
        and run["operation"] == skill.operation
        and skill.target in (run["target"], run.get("bound_target"))
        for run in runs
    )


class Capability:
    def __init__(self, perception, memory):
        self.perception = perception
        self.memory = memory
        self.goals = {}
        self.operations = frozenset()

    def replace(self, goal):
        if goal.strength:
            self.goals[goal.goal_id] = goal
        else:
            self.goals.pop(goal.goal_id, None)

    def current(self):
        p = self.perception
        values = {key: p.get(*field).state.value for key, field in REQUIRED.items()}
        for key, field in OPTIONAL.items():
            observation = p.get(*field)
            if observation.frame is not None:
                values[key] = observation.state.value
        return values

    def foods(self):
        p = self.perception
        if not p.operation_ready("EAT"):
            return
        for target in ("bread", "apple"):
            if p.get("Inventory", target).state.value and self.memory.classify(target) == "Food":
                yield replace(EAT, target=target)

    def candidates(self, goal_limit=2, *, skip=0):
        goals = sorted(self.goals.values(), key=lambda g: (-g.strength, g.goal_id))
        allowed = {
            g.goal_id for g in goals[skip : None if goal_limit is None else skip + goal_limit]
        }
        for skill in SKILLS:
            goal = self.goals.get(Schema.rules[skill.meter][0])
            if not goal or goal.goal_id not in allowed or skill.operation not in self.operations:
                continue
            if self.perception.get(skill.meter).state.value is None:
                continue
            if skill.skill_id == "EAT":
                foods = tuple(self.foods())
                if not foods:
                    continue
                skill = foods[0] if len(foods) == 1 else FOOD
            elif not self.perception.operation_ready(skill.operation):
                continue
            elif skill.skill_id == "REST" and not rest_site_ready(self.perception):
                continue
            elif skill.skill_id == "MOVE" and self.perception.get("AtShelter").state.value == 1:
                continue
            yield Candidate(skill, goal.goal_id, goal.strength)
        inspect = Schema.rules["StepOpen"][0]
        if inspect in allowed and "MOVE" in self.operations:
            target = adjacent_target(self.perception)
            if target is not None:
                skill = Skill("MOVE", "MOVE", "StepOpen", target)
                yield Candidate(skill, inspect, self.goals[inspect].strength)
        if THREAT_GOAL in allowed and "ATTACK" in self.operations:
            target = hostile_target(self.perception)
            if target is not None:
                skill = attack_skill(target)
                yield Candidate(skill, THREAT_GOAL, self.goals[THREAT_GOAL].strength)
        if CHAT_GOAL in allowed and "CHAT" in self.operations:
            goal = self.goals[CHAT_GOAL]
            binding = goal.speech
            if binding is not None:
                skill = Skill(
                    "REPLY", "CHAT", "Speech", str(binding.speech.sequence), profile="THINK_REPLY"
                )
                yield Candidate(skill, goal.goal_id, goal.strength, binding)


def premise(skill_id, values, target="bread"):
    if skill_id == "MOVE" and target.startswith("step:"):
        return tuple(values.get(k) for k in ("step_target", "step_open", "at_step"))
    keys = {
        "EAT": ("hunger", target),
        "EAT_FOOD": ("hunger", "bread", "apple"),
        "REST": ("health", "stationary", "threat"),
        "MOVE": ("return_margin",),
        "ATTACK": ("hostile_id", "hostile_since", "hostile_reach", "threat"),
    }[skill_id]
    return tuple(values.get(k) for k in keys)


def repeat_blocked(last, skill, current):
    if not last or last["reason"] == "BUSY":
        return False
    if last["outcome"] == "SUCCESS" and last["reason"] != "RESTED_NO_RECOVERY":
        return False
    basis = premise(skill.skill_id, current, skill.target)
    if premise(skill.skill_id, last["before"], skill.target) != basis:
        return False
    if last["outcome"] is None:
        after = last["after"]
        # A revoked witness can be renewed, but never replay an issued operation.
        if last["reason"] in (
            "STALE_BINDING", "STALE_TARGET", "NO_TARGET_SELECTED", "TARGET_INVALID_OR_DUPLICATE"
        ) and not operation_ready(
            skill.operation, after.get("hand_ready", 1) == 1, after.get("nearby_ready", 1) == 1
        ):
            return False
        if last["reason"] == "STALE_BINDING" and last["after_sequence"] > last["before_sequence"]:
            return premise(skill.skill_id, after, skill.target) == basis
    return True


def compact_select(body, max_chars):
    """Shrink only the request view. Option bindings and the original events stay intact."""
    # Keep the event and run references, result and source. The full before,
    # after, native receipts and identifiers still live in Continuity.
    for event in body["recent"]:
        event["payload"] = {
            key: value
            for key, value in event["payload"].items()
            if key in (
                "run_id", "skill_id", "version", "target", "bound_target", "outcome", "reason"
            )
        }
    if len(json.dumps(body, ensure_ascii=False, separators=(",", ":"))) <= max_chars:
        return
    # At the smallest observed tier retain the one DIRECT choice and DEFER.
    # Its Goal ID and score already carry the Goal and strength. Do not fold
    # PICK, speech, competing choices or active runs into that representation.
    if body["profile"] != "DECISION" or body["active"] or len(body["options"]) != 2:
        return
    label, offered = next(iter(body["options"].items()))
    skill = offered["skill"]
    if skill["profile"] != "DIRECT":
        return
    binding = {k: skill[k] for k in ("skill_id", "target", "version")}
    body["options"] = {**body["options"], label: dict(offered, skill=binding)}
    del body["goals"], body["active"], body["understanding"]
    if body["recent"]:
        event = body["recent"][0]
        detail = event["payload"]
        # Session + sequence identifies a Continuity event, not a Memory ID.
        body["recent"] = [
            dict(
                at=f"{event['session_id']}#{event['sequence']}",
                run=f"{event['source']}:{detail['run_id']}",
                skill_id=detail["skill_id"],
                target=detail.get("bound_target", detail["target"]),
                outcome=detail["outcome"],
                reason=detail["reason"],
            )
        ]


class Context:
    def __init__(self, state, capability):
        self.state = state
        self.capability = capability
        self.active = lambda: ()
        self.blocked = lambda _: False
        self.request_decision = lambda: None
        self._recent_damage = None

    def subscribe(self, notify):
        cap = self.capability
        p = cap.perception
        route_risk = (p.body_epoch, None)
        last_grant = -1
        last_threat = -1

        def changed(observation):
            nonlocal route_risk, last_grant, last_threat
            state = observation.state
            if state.type == "ReturnMargin" and state.subject == "self":
                risk = None if state.value is None else state.value < 5
                if route_risk != (p.body_epoch, risk):
                    route_risk = (p.body_epoch, risk)
                    notify()
                return
            if state.type in ("HandReady", "NearbyReady"):
                if (
                    not cap.operations or state.subject != "self"
                    or state.value != 1 or last_grant == p.sequence
                ):
                    return
                # Apply the same active, prior-result and Top-K fallback rules as L1.
                options, _ = self._options(
                    cap.current(), None, self.state.continuity.recent(), tuple(self.active())
                )
                if any(
                    not operation_ready(
                        c.skill.operation,
                        hand=state.type != "HandReady",
                        nearby=state.type != "NearbyReady",
                    )
                    for c in options.values()
                ):
                    last_grant = p.sequence
                    notify()
                return
            if state.type in THREAT_SIGNALS and state.subject == "self":
                if last_threat == p.sequence:
                    return
                last_threat = p.sequence
                # A generic threat may interrupt rest; it cannot identify an NPC.
                if p.get("HostileEntity").frame is not None:
                    strength = 0.95 if p.get("Threat").state.value == 1 else 0
                    cap.replace(Goal(THREAT_GOAL, strength, "危険を避けたい", p.sequence))
                    notify()
                elif "REST" in cap.operations and Schema.rules["BodyHealth"][0] in cap.goals:
                    notify()
                return
            if state.type == "AtShelter" and state.subject == "self":
                if Schema.rules["ReturnMargin"][0] in cap.goals:
                    notify()
                return
            if state.type in Schema.rules:
                if state.subject == "self":
                    notify()
                return
            meter, subject = (
                ("BodyHunger", state.subject)
                if state.type == "Inventory"
                else ("BodyHealth", "self")
            )
            if (
                state.subject == subject
                and (state.type != "Inventory" or subject in ("bread", "apple"))
                and Schema.rules[meter][0] in self.capability.goals
            ):
                notify()

        token = p.subscribe(
            (
                *Schema.rules, *THREAT_SIGNALS, "Inventory", "Stationary",
                "HandReady", "NearbyReady", "AtShelter",
            ),
            changed,
        )
        def note_damage(frame):
            if frame.body_change is not None or frame.damage is not None:
                self._recent_damage = frame if frame.damage is not None else None

        release_frames = p.subscribe_frames(note_damage)
        self.request_decision = notify

        def unsubscribe():
            release_frames()
            p.unsubscribe(token)
            self.request_decision = lambda: None

        return unsubscribe

    def compile_reply(self, binding, ref, max_chars):
        understanding = self.state.understanding
        data = dict(
            profile="THINK_REPLY",
            speech=binding.speech.text,
            current=self.capability.current(),
            soul=self.state.soul.text,
            understanding=[],
        )

        def render():
            return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

        if len(render()) > max_chars:
            return None
        included = set()
        for entry in sorted(understanding.entries, key=lambda e: "GENERAL" not in e["goal_tags"]):
            item = {
                "id": entry["id"],
                "text": entry["text"],
                "lenses": entry["lenses"],
                "epistemic_status": entry["epistemic_status"],
            }
            data["understanding"].append(item)
            if len(render()) > max_chars:
                data["understanding"].pop()
                continue
            included.add(item["id"])
        return ReplyInput(ref, binding, render(), understanding.revision, frozenset(included))

    def _options(self, current, pick, recent, active):
        cap = self.capability
        options = {}
        seen = set()
        extracted = []

        def eligible(candidates):
            for candidate in candidates:
                extracted.append(candidate.view())
                skill = candidate.skill
                key = (skill.operation, skill.target)
                if key in seen or self.blocked(skill.operation) or active_target(active, skill):
                    continue
                seen.add(key)
                yield candidate

        if pick is not None:
            candidates = (Candidate(s, pick.goal_id, 0) for s in cap.foods())
        else:
            candidates = cap.candidates()

        def add(candidates):
            for candidate in eligible(candidates):
                skill = candidate.skill
                last = next(
                    (
                        e["payload"]
                        for e in recent
                        if e["session_id"] == cap.perception.session_id
                        and e["payload"]["before_sequence"] >= cap.perception.body_since
                        and e["payload"]["skill_id"] == skill.skill_id
                        and e["payload"]["target"] == skill.target
                    ),
                    None,
                )
                if (
                    pick is None
                    and candidate.speech is None
                    and repeat_blocked(last, skill, current)
                ):
                    continue
                options[ascii_uppercase[len(options)]] = candidate

        add(candidates)
        if not options and pick is None and len(cap.goals) > 2:
            add(cap.candidates(skip=2))
        return options, extracted

    def compile(self, max_chars, pick=None):
        # One optional observation for the next ordinary DECISION prompt.
        # No trigger, queue, action binding, or memory write is created.
        damage = self._recent_damage if pick is None else None
        cap = self.capability
        current = cap.current()
        recent = self.state.continuity.recent()
        active = tuple(self.active())
        options, extracted = self._options(current, pick, recent, active)
        if not options:
            return None
        options[ascii_uppercase[len(options)]] = None
        soul = self.state.soul.get_prompt(max_chars)
        if not soul:
            logging.warning("Soul exceeds SELECT input budget")
            return None
        body = dict(
            current=current,
            goals=[g.view() for g in cap.goals.values()],
            options={k: c.view() if c else "DEFER" for k, c in options.items()},
            soul=soul[0],
            understanding=[],
            recent=[
                {
                    **e,
                    "payload": {
                        k: v for k, v in e["payload"].items() if k != "understanding_changes"
                    },
                }
                for e in recent[:1]
            ],
            active=[
                {k: r[k] for k in ("run_id", "skill_id", "target", "operation")} for r in active
            ],
            profile="PICK" if pick is not None else "DECISION",
        )

        def render():
            return json.dumps(body, ensure_ascii=False, separators=(",", ":"))

        if len(render()) > max_chars:
            # The full records already informed repeat suppression. Only the
            # optional history display may disappear, never a current choice.
            without_history = dict(body, recent=[])
            compact_select(body, max_chars)
            if body["recent"] and len(render()) > max_chars:
                compact = body
                body = without_history
                if len(render()) > max_chars:
                    body = dict(compact, recent=[])
        if len(render()) > max_chars:
            logging.warning("Required SELECT context exceeds input budget")
            return None
        if damage is not None:
            self._recent_damage = None
            body["recent_damage"] = {
                "frame_sequence": damage.sequence,
                "observed_source": damage.damage.observed_source,
            }
            if len(render()) > max_chars:
                del body["recent_damage"]
        if "understanding" not in body:
            return render(), options, extracted
        for entry in self.state.understanding.entries:
            body["understanding"].append(entry["text"])
            if len(render()) > max_chars:
                body["understanding"].pop()
                break
        return render(), options, extracted


class BackendStopUnknown(RuntimeError):
    """Normal Runtime fault: this Cognition cannot reuse the slot."""


def _discard_reply(reply):
    if not reply.cancelled():
        reply.exception()


class Cognition:
    def __init__(self, context, backend, stop):
        self.context = context
        self.backend = backend
        self.slot = asyncio.Lock()
        self.max_chars = 4096
        self.latest = None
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
        self.stop_timeout = 5
        self.stop = stop
        self._reusable = True
        self._backend_ready = True
        self._budget = None
        self._waiting = None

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

    async def _confirm_stop(self, request, view, reason):
        self.phase = view["status"] = "STOPPING"
        # Latch before awaiting: an error or another cancellation cannot make the slot usable.
        self._reusable = False
        request.reply.add_done_callback(_discard_reply)
        try:
            async with asyncio.timeout(self.stop_timeout) as budget:
                stopped = await request.stop()
        except (Exception, asyncio.CancelledError) as exc:
            view["status"] = "STOP_UNKNOWN"
            raise BackendStopUnknown("Inference stop was not confirmed") from exc
        if budget.expired() or stopped is not True:
            view["status"] = "STOP_UNKNOWN"
            raise BackendStopUnknown("Inference stop was not confirmed")
        view["status"] = reason
        self._reusable = True

    async def _infer(self, begin, view, *, timeout=None):
        loop = asyncio.get_running_loop()
        body = self.context.capability.perception
        epoch = body.body_epoch
        self.phase = "INFERENCE"
        level = "L1" if view is self.latest else "L2"
        self._inputs.pop(level, None)
        view["decision_id"] = uuid4().hex
        view["has_input"] = False
        if self._budget:
            view["budget"] = asdict(self._budget.select if level == "L1" else self._budget.think)
        submitted = []
        started = loop.time()
        try:
            request = begin()
        except Exception:
            view["status"] = "ERROR"
            raise
        if self.dev_prompts and hasattr(request, "on_submission"):
            request.on_submission = submitted.append
        waiting = self._waiting = asyncio.shield(request.reply)
        try:
            try:
                async with asyncio.timeout(self.inference_timeout if timeout is None else timeout):
                    answer = await waiting
            finally:
                self._waiting = None
                view["inference_ms"] = round((loop.time() - started) * 1000, 2)
        except ContextOverflow:
            await self._confirm_stop(request, view, "CONTEXT_OVERFLOW")
            return None
        except PreparationOutage:
            await self._confirm_stop(request, view, "UNAVAILABLE")
            self._backend_ready = False
            # One verified readiness edge, never an unbounded recompile/retry loop.
            if self.on_backend_outage is None or self._recovered_without_reply:
                raise
            if not self.stop.is_set():
                self._recovered_without_reply = True
                self.on_backend_outage()
            return None
        except TimeoutError:
            await self._confirm_stop(request, view, "TIMEOUT")
            logging.warning("Inference timed out")
            return None
        except asyncio.CancelledError:
            caller_cancelled = asyncio.current_task().cancelling()
            closing = self.stop.is_set() or epoch != body.body_epoch
            if caller_cancelled or closing:
                await self._confirm_stop(request, view, "CANCELLED")
                if caller_cancelled:
                    raise
                return None
            await self._confirm_stop(request, view, "ERROR")
            raise ConnectionError("Inference reply cancelled by backend") from None
        except Exception:
            await self._confirm_stop(request, view, "ERROR")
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

    async def reply(self, binding, ref):
        # Same slot/stop handling as SELECT; pass the bound event, not the latest perception.
        body = self.context.capability.perception
        epoch = body.body_epoch
        async with self.acquired_slot() as acquired:
            if not acquired or not body.body_available or epoch != body.body_epoch:
                return None
            try:
                if not self._reusable:
                    raise BackendStopUnknown("Reply slot is not reusable")
                if self.stop.is_set() or not self._backend_ready:
                    return None
                begin = getattr(self.backend, "begin_reply", None)
                if begin is None:
                    return None
                budget = self._budget.think if self._budget else None
                max_chars = budget.max_input_chars if budget else self.max_chars
                request = self.context.compile_reply(binding, ref, max_chars)
                if request is None:
                    return None
                view = self.latest_think = {
                    "profile": "THINK_REPLY",
                    "status": "INFERENCE",
                    "characters": len(request.prompt),
                    "run_id": ref.run_id,
                    "input_sequence": binding.speech.sequence,
                }
                if budget:
                    raw = await self._infer(
                        lambda: begin(request, max_tokens=budget.max_output_tokens),
                        view,
                        timeout=budget.max_inference_time,
                    )
                else:
                    raw = await self._infer(lambda: begin(request), view)
                result = parse_reply(request, raw)
                if view["status"] == "INFERENCE":
                    view["status"] = "VALID" if result is not None else "INVALID"
                return result
            finally:
                self.phase = "IDLE" if self._reusable else "STOP_UNKNOWN"

    async def decide(self, pending=None, *, pick=None):
        loop = asyncio.get_running_loop()
        requested = loop.time()
        body = self.context.capability.perception
        epoch = body.body_epoch
        if pending is not None:
            pending.clear()  # Consume only the initiating edge, before any slot wait.
        async with self.acquired_slot() as acquired:
            if epoch != body.body_epoch:
                return None  # Do not consume a newly restored body's notification.
            if not acquired or not body.body_available:
                return None
            try:
                if not self._reusable:
                    raise BackendStopUnknown("SELECT slot is not reusable")
                if self.stop.is_set():
                    return None
                waited = loop.time() - requested
                if not self._backend_ready:
                    return None
                self.phase = "COMPILE"
                budget = self._budget.select if self._budget else None
                max_chars = budget.max_input_chars if budget else self.max_chars
                if pending is not None:
                    pending.clear()  # This compile includes all observations seen during the wait.
                compiled = self.context.compile(max_chars, pick)
                if compiled is None:
                    return None
                prompt, options, extracted = compiled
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
                    "input_sequence": self.context.capability.perception.sequence,
                }
                if self.mock_fixture:
                    self._inputs["mock"] = prompt
                self.latest = view
                answer = await self._infer(
                    lambda: self.backend.begin_select(prompt, tuple(options)),
                    view,
                    timeout=budget.max_inference_time if budget else None,
                )
                if view["status"] != "INFERENCE":
                    return None
                if type(answer) is not str or answer not in options:
                    view["status"] = "INVALID_IDENTIFIER"
                    logging.warning("Invalid SELECT identifier")
                    return None
                view["selected"] = answer
                view["status"] = "SELECTED" if options[answer] else "DEFER"
                return answer, options[answer]
            finally:
                self.phase = "IDLE" if self._reusable else "STOP_UNKNOWN"
