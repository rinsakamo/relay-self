"""Fixed A2 schemas, registered DIRECT skills and bounded L1 context."""

import asyncio
import json
import logging
from dataclasses import asdict, dataclass, replace
from string import ascii_uppercase

from .observations import OPTIONAL, REQUIRED


@dataclass(frozen=True)
class Goal:
    goal_id: str
    strength: float
    description: str
    sequence: int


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
        return {
            "EAT": ((self.meter, "self"), ("Inventory", self.target)),
            "REST": ((self.meter, "self"), ("Stationary", "self")),
            "BRACE": (("Threat", "self"),),
            "MOVE": (("AtShelter", "self"),),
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


@dataclass(frozen=True)
class Candidate:
    skill: Skill
    goal_id: str
    score: float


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
                extracted.append(asdict(candidate))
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
                        and e["payload"]["skill_id"] == skill.skill_id
                        and e["payload"]["target"] == skill.target
                    ),
                    None,
                )
                if (
                    pick is None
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
            goals=[asdict(g) for g in cap.goals.values()],
            options={k: asdict(c) if c else "DEFER" for k, c in options.items()},
            soul=soul[0],
            understanding=[],
            recent=recent[:1],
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


class Cognition:
    def __init__(self, context, backend):
        self.context = context
        self.backend = backend
        self.slot = asyncio.Lock()
        self.max_chars = 4096
        self.latest = None
        self.phase = "IDLE"

    async def decide(self, pending=None, *, pick=None):
        loop = asyncio.get_running_loop()
        requested = loop.time()
        self.phase = "WAIT"
        try:
            async with self.slot:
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
                self.phase = "INFERENCE"
                started = loop.time()
                try:
                    async with asyncio.timeout(5):
                        answer = await self.backend.select(prompt, tuple(options))
                except TimeoutError:
                    view["status"] = "TIMEOUT"
                    logging.warning("SELECT timed out")
                    return None
                except asyncio.CancelledError:
                    view["status"] = "CANCELLED"
                    raise
                except Exception:
                    view["status"] = "ERROR"
                    raise
                finally:
                    view["inference_ms"] = round((loop.time() - started) * 1000, 2)
                if type(answer) is not str or answer not in options:
                    view["status"] = "INVALID_IDENTIFIER"
                    logging.warning("Invalid SELECT identifier")
                    return None
                view["selected"] = answer
                view["status"] = "SELECTED" if options[answer] else "DEFER"
                return answer, options[answer]
        finally:
            self.phase = "IDLE"
