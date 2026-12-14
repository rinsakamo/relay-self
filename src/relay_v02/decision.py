"""Fixed A2 schemas, registered DIRECT skills and bounded L1 context."""

import asyncio
import json
import logging
from dataclasses import asdict, dataclass, replace
from string import ascii_uppercase

from .chat import SpeechBinding
from .think import ReplyInput, parse_reply

CHAT_GOAL = "communication:RESPOND:self"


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
    }

    def __init__(self, replace):
        self.replace = replace

    def observe(self, observation):
        state = observation.state
        if state.subject != "self" or state.value is None:
            return
        key, description = self.rules[state.type]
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


# Single inventory slot, bound to bread. REST uses the mock body's rest operation.
EAT = Skill("EAT", "EAT", "BodyHunger", "bread")
FOOD = replace(EAT, skill_id="EAT_FOOD", target="Food", profile="ROUTINE")
BRACE = Skill("BRACE", "BRACE", "Threat", "self")
SKILLS = (
    EAT,
    Skill("REST", "REST", "BodyHealth", "self"),
    Skill("MOVE", "MOVE", "ReturnMargin", "shelter"),
)


@dataclass(frozen=True)
class Candidate:
    skill: Skill
    goal_id: str
    score: float
    speech: SpeechBinding | None = None

    def view(self):
        return dict(skill=asdict(self.skill), goal_id=self.goal_id, score=self.score)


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
        values = dict(
            hunger=p.get("BodyHunger").state.value,
            health=p.get("BodyHealth").state.value,
            bread=p.get("Inventory", "bread").state.value,
            stationary=p.get("Stationary").state.value,
        )

        for name, kind, subject in (
            ("apple", "Inventory", "apple"),
            ("return_margin", "ReturnMargin", "self"),
            ("threat", "Threat", "self"),
        ):
            observation = p.get(kind, subject)
            if observation.frame is not None:
                values[name] = observation.state.value
        return values

    def foods(self):
        p = self.perception
        for target in ("bread", "apple"):
            if p.get("Inventory", target).state.value and self.memory.classify(target) == "Food":
                yield replace(EAT, target=target)

    def candidates(self, goal_limit=2, *, skip=0):
        values = self.current()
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
            elif skill.skill_id == "REST" and values["stationary"] != 1:
                continue
            yield Candidate(skill, goal.goal_id, goal.strength)
        if CHAT_GOAL in allowed and "CHAT" in self.operations:
            goal = self.goals[CHAT_GOAL]
            binding = goal.speech
            if binding is not None:
                skill = Skill(
                    "REPLY", "CHAT", "Speech", str(binding.speech.sequence), profile="THINK_REPLY"
                )
                yield Candidate(skill, goal.goal_id, goal.strength, binding)


def premise(skill_id, values, target="bread"):
    keys = {
        "EAT": ("hunger", target),
        "EAT_FOOD": ("hunger", "bread", "apple"),
        "REST": ("health", "stationary"),
        "MOVE": ("return_margin",),
    }[skill_id]
    return tuple(values.get(k) for k in keys)


class Context:
    def __init__(self, state, capability):
        self.state = state
        self.capability = capability
        self.active = lambda: ()
        self.blocked = lambda _: False

    def subscribe(self, notify):
        route_risk = None

        def changed(observation):
            nonlocal route_risk
            state = observation.state
            if state.type == "ReturnMargin" and state.subject == "self":
                risk = None if state.value is None else state.value < 5
                if route_risk != risk:
                    route_risk = risk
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

        p = self.capability.perception
        token = p.subscribe((*Schema.rules, "Inventory", "Stationary"), changed)
        return lambda: p.unsubscribe(token)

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

    def compile(self, max_chars, pick=None):
        cap = self.capability
        current = cap.current()
        recent = self.state.continuity.recent()
        active = tuple(self.active())
        options = {}
        seen = set()
        extracted = []

        def eligible(candidates):
            for candidate in candidates:
                extracted.append(candidate.view())
                skill = candidate.skill
                key = (skill.operation, skill.target)
                if (
                    key in seen
                    or self.blocked(skill.operation)
                    or any(
                        r["operation"] == skill.operation
                        and (r["target"] == skill.target or r.get("bound_target") == skill.target)
                        for r in active
                    )
                ):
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
                        and e["payload"]["skill_id"] == skill.skill_id
                        and e["payload"]["target"] == skill.target
                    ),
                    None,
                )
                if (
                    pick is None
                    and candidate.speech is None
                    and last
                    and last["outcome"] != "SUCCESS"
                    and last["reason"] != "BUSY"
                    and premise(skill.skill_id, last["before"], skill.target)
                    == premise(skill.skill_id, current, skill.target)
                ):
                    continue
                options[ascii_uppercase[len(options)]] = candidate

        add(candidates)
        if not options and pick is None and len(cap.goals) > 2:
            add(cap.candidates(skip=2))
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
            logging.warning("Required SELECT context exceeds input budget")
            return None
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
        self.phase = "IDLE"
        self.inference_timeout = 5
        self.stop_timeout = 5
        self.stop = stop
        self._reusable = True
        self._waiting = None

    def shutdown(self):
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

    async def _infer(self, begin, view):
        loop = asyncio.get_running_loop()
        self.phase = "INFERENCE"
        started = loop.time()
        try:
            request = begin()
        except Exception:
            view["status"] = "ERROR"
            raise
        waiting = self._waiting = asyncio.shield(request.reply)
        try:
            try:
                async with asyncio.timeout(self.inference_timeout):
                    answer = await waiting
            finally:
                self._waiting = None
                view["inference_ms"] = round((loop.time() - started) * 1000, 2)
        except TimeoutError:
            await self._confirm_stop(request, view, "TIMEOUT")
            logging.warning("Inference timed out")
            return None
        except asyncio.CancelledError:
            caller_cancelled = asyncio.current_task().cancelling()
            closing = self.stop.is_set()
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
        if self.stop.is_set():
            view["status"] = "CANCELLED"
            return None
        return answer

    async def reply(self, binding, ref):
        # Same slot/stop handling as SELECT; pass the bound event, not the latest perception.
        async with self.slot:
            try:
                if not self._reusable:
                    raise BackendStopUnknown("Reply slot is not reusable")
                if self.stop.is_set():
                    return None
                begin = getattr(self.backend, "begin_reply", None)
                if begin is None:
                    return None
                request = self.context.compile_reply(binding, ref, self.max_chars)
                if request is None:
                    return None
                view = {"status": "INFERENCE"}
                raw = await self._infer(lambda: begin(request), view)
                return parse_reply(request, raw)
            finally:
                self.phase = "IDLE" if self._reusable else "STOP_UNKNOWN"

    async def decide(self, pending=None, *, pick=None):
        loop = asyncio.get_running_loop()
        requested = loop.time()
        async with self.slot:
            try:
                if not self._reusable:
                    raise BackendStopUnknown("SELECT slot is not reusable")
                if self.stop.is_set():
                    return None
                waited = loop.time() - requested
                if pending is not None:
                    pending.clear()
                self.phase = "COMPILE"
                compiled = self.context.compile(self.max_chars, pick)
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
                    "prompt": prompt,
                }
                self.latest = view
                answer = await self._infer(
                    lambda: self.backend.begin_select(prompt, tuple(options)), view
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
