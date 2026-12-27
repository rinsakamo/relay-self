"""Real Runtime: working and loss of observed quiet evidence are distinct."""
import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.imagine import IMAGINE_GOAL
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import State
from relay_v02.plugins import MockBackend, MockInference, SurvivalWorld
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started

CHEST = ObservedBlock(1, 64, 0, "chest")
TRUNK = ObservedBlock(0, 64, 1, "oak_log")


class Body(SurvivalWorld):
    def __init__(self, landmarks=(CHEST,), **kwargs):
        super().__init__(health=20, bread=1, apple=0, threat=0, **kwargs)
        self.handlers = {"EAT": self.eat}
        self.landmarks = landmarks
        self.level = "minecraft:overworld"
        self.epoch = 1
        self.nearby = 1
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

    def states(self):
        return (*super().states(), State("NearbyReady", self.nearby),
                State("HandReady", 1), State("PositionX", 0),
                State("PositionY", 64), State("PositionZ", 0))

    async def observe(self):
        frame = await super().observe()
        return replace(
            frame, environment_features=(), observed_objects=ObservedObjects(
                self.level, self.epoch, self.landmarks, (),
            ) if self.landmarks else None,
        )

    async def before_apply(self, operation):
        self.calls.append(operation)
        self.started.set()
        await self.release.wait()


class Backend(MockBackend):
    def __init__(self, defer=False):
        self.defer = defer
        self.selects = []
        self.imagines = []

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.selects.append(data)
        return next(
            (k for name in ("EAT", "IMAGINE") for k, row in data["options"].items()
             if not self.defer and row != "DEFER" and row["skill"]["skill_id"] == name),
            identifiers[-1],
        )

    def begin_imagine(self, request, *, admit, max_tokens=None):
        async def think():
            if not admit():
                return ""
            self.imagines.append(json.loads(request.prompt))
            return json.dumps({
                "result": {
                    "question": "この目印を利用できるだろうか？",
                    "hypotheses": [{"claim": "目印になるかもしれない。",
                                    "prediction": "次回確認する。"}],
                },
            })

        return MockInference(asyncio.create_task(think()))


def eligible(session):
    context = session.execution.cognition.context
    cap = context.capability
    options, _ = context._options(
        cap.current(include_episode=True), None, session.individual.continuity.recent(),
        tuple(context.active()),
    )
    return {c.skill.skill_id for c in options.values()}


async def observed(session, body):
    await session.perception.wait_through(body.publish())
    await asyncio.sleep(0)


@pytest.mark.parametrize("change", ["none", "posture", "landmark", "scope", "readiness", "danger"])
def test_unselected_imagine_survives_only_valid_evidence_during_eat(tmp_path, change):
    async def run():
        root = tmp_path / "self"
        create(root, "手元の食事を終えたら観測したものを考えたい。", [])
        body, backend = Body(), Backend()
        stop, worker, session = await started(root, backend, body)
        cap = session.execution.capability
        try:
            await asyncio.wait_for(body.started.wait(), 2)
            assert set(row["skill"]["skill_id"] for row in backend.selects[0]["options"].values()
                       if row != "DEFER") == {"EAT", "IMAGINE"}
            opening = cap.goals[IMAGINE_GOAL]
            assert opening.idle_landmark.block == CHEST
            if change == "posture":
                body.stationary = 0
            elif change == "landmark":
                body.landmarks = ()
            elif change == "scope":
                body.epoch = 2
            elif change == "readiness":
                body.nearby = None
            elif change == "danger":
                body.threat = 1
            await observed(session, body)
            for _ in range(3):
                await observed(session, body)
            assert "IMAGINE" not in eligible(session)
            assert not backend.imagines
            if change == "none":
                assert cap.goals[IMAGINE_GOAL] == opening
            else:
                assert IMAGINE_GOAL not in cap.goals
                # Return the original evidence so this is a true invalidation
                # control, not a permanent absence of candidate support.
                body.stationary, body.landmarks, body.epoch = 1, (CHEST,), 1
                body.nearby, body.threat = 1, 0
                await observed(session, body)
            body.release.set()
            await until(lambda: any(r["skill_id"] == "EAT" for r in events(session, "RUN_ENDED")))
            assert body.hunger == 20 and body.bread == 0
            if change == "none":
                await until(lambda: any(r["skill_id"] == "IMAGINE" for r in events(session, "RUN_ENDED")))
                assert [r["skill_id"] for r in events(session, "RUN_ENDED")] == ["EAT", "IMAGINE"]
                assert backend.imagines[0]["idle_landmark"]["block"]["block"] == "chest"
                assert len(backend.imagines) == 1
                count = len(backend.selects)
                for _ in range(8):
                    await observed(session, body)
                assert len(backend.selects) == count
            elif change != "scope":
                # An actual invalidation retires this opening per IMAGINE
                # policy. A different newly observed kind can still open.
                for _ in range(8):
                    await observed(session, body)
                assert not backend.imagines and IMAGINE_GOAL not in cap.goals
                body.landmarks = (CHEST, TRUNK)
                await observed(session, body)
                await until(lambda: len(backend.imagines) == 1)
                assert backend.imagines[0]["idle_landmark"]["block"]["block"] == "oak_log"
            # Scope is a new observation episode, so the old binding must
            # be retired even if a fresh kind/episode can later open.
            assert body.calls == ["EAT"]
        finally:
            body.release.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_novel_landmark_while_busy_is_not_consumed_before_idle(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "食事後に興味のあるものを考える。", [])
        body, backend = Body(landmarks=()), Backend()
        stop, worker, session = await started(root, backend, body)
        try:
            await asyncio.wait_for(body.started.wait(), 2)
            body.landmarks = (CHEST,)
            await observed(session, body)
            assert IMAGINE_GOAL not in session.execution.capability.goals
            body.release.set()
            await until(lambda: any(r["skill_id"] == "EAT" for r in events(session, "RUN_ENDED")))
            await observed(session, body)
            await until(lambda: bool(backend.imagines))
            assert backend.imagines[0]["idle_landmark"]["block"]["block"] == "chest"
        finally:
            body.release.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_defer_still_does_not_poll_valid_imagine(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "見送る場合は観測を続ける。", [])
        body, backend = Body(hunger=20), Backend(defer=True)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: session.execution.defers == 1)
            opening = session.execution.capability.goals[IMAGINE_GOAL]
            for _ in range(20):
                await observed(session, body)
            assert len(backend.selects) == 1
            assert session.execution.capability.goals[IMAGINE_GOAL] == opening
            assert not backend.imagines and not body.calls
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())
