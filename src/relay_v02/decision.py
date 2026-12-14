"""Fixed A2 schemas, registered DIRECT skills and bounded L1 context."""

import asyncio
import json
import logging
from dataclasses import asdict, dataclass
from string import ascii_uppercase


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
    }

    def __init__(self, replace):
        self.replace = replace

    def observe(self, observation):
        state = observation.state
        if state.subject != "self" or state.value is None:
            return
        key, description = self.rules[state.type]
        self.replace(Goal(key, (20 - state.value) / 20, description, observation.frame.sequence))


@dataclass(frozen=True)
class Skill:
    skill_id: str
    operation: str
    meter: str
    target: str
    version: int = 1
    profile: str = "DIRECT"


# Single inventory slot, bound to bread. REST uses the mock body's rest operation.
SKILLS = (Skill("EAT", "EAT", "BodyHunger", "bread"), Skill("REST", "REST", "BodyHealth", "self"))


@dataclass(frozen=True)
class Candidate:
    skill: Skill
    goal_id: str
    score: float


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
        return dict(
            hunger=p.get("BodyHunger").state.value,
            health=p.get("BodyHealth").state.value,
            bread=p.get("Inventory", "bread").state.value,
            stationary=p.get("Stationary").state.value,
        )

    def candidates(self):
        values = self.current()
        for skill in SKILLS:
            goal = self.goals.get(Schema.rules[skill.meter][0])
            if not goal or skill.operation not in self.operations:
                continue
            if self.perception.get(skill.meter).state.value is None:
                continue
            if skill.skill_id == "EAT":
                if not values["bread"] or self.memory.classify(skill.target) != "Food":
                    continue
            elif values["stationary"] != 1:
                continue
            yield Candidate(skill, goal.goal_id, goal.strength)


def premise(skill_id, values):
    keys = ("hunger", "bread") if skill_id == "EAT" else ("health", "stationary")
    return tuple(values[k] for k in keys)


class Context:
    def __init__(self, state, capability):
        self.state = state
        self.capability = capability

    def subscribe(self, notify):
        def changed(observation):
            state = observation.state
            if state.type in Schema.rules:
                if state.subject == "self":
                    notify()
                return
            meter, subject = (
                ("BodyHunger", "bread") if state.type == "Inventory" else ("BodyHealth", "self")
            )
            if state.subject == subject and Schema.rules[meter][0] in self.capability.goals:
                notify()

        p = self.capability.perception
        token = p.subscribe((*Schema.rules, "Inventory", "Stationary"), changed)
        return lambda: p.unsubscribe(token)

    def compile(self, max_chars):
        cap = self.capability
        current = cap.current()
        recent = self.state.continuity.recent()
        options = {}
        for candidate in cap.candidates():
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
                last
                and last["outcome"] != "SUCCESS"
                and premise(skill.skill_id, last["before"]) == premise(skill.skill_id, current)
            ):
                continue
            options[ascii_uppercase[len(options)]] = candidate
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
        return render(), options


class Cognition:
    def __init__(self, context, backend):
        self.context = context
        self.backend = backend
        self.slot = asyncio.Lock()
        self.max_chars = 4096

    async def decide(self, pending):
        async with self.slot:
            pending.clear()
            compiled = self.context.compile(self.max_chars)
            if compiled is None:
                return None
            prompt, options = compiled
            try:
                async with asyncio.timeout(5):
                    answer = await self.backend.select(prompt, tuple(options))
            except TimeoutError:
                logging.warning("SELECT timed out")
                return None
            if type(answer) is not str or answer not in options:
                logging.warning("Invalid SELECT identifier")
                return None
            return answer, options[answer]
