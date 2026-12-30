"""Observed curiosity does not manufacture a SELECT or a MOVE grant."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEntityFact, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody, _location, _observed_entity_kinds
from relay_v02.control import inspect
from relay_v02.decision import CURIOSITY_GOAL
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import SurvivalWorld
from relay_v02.storage import create, restore
from test_v02_a2 import Trace, exercise, until
from test_v02_b1_stop import started
from test_v02_b2_live_move import CONFIG, ScriptedChild

EXPLORATION_STEP = "exploration:INSPECT:self"


class SeenWorld(SurvivalWorld):
    def __init__(self, kinds, *, foothold=None, **kw):
        super().__init__(**kw)
        self.kinds = kinds
        self.foothold = foothold
        self.handlers["MOVE"] = self.go_home  # Capability exists; no test executes it.

    def states(self):
        return super().states() + (
            State("StepOpen", self.foothold),
            State("NearbyReady", 1),
            State("StepTarget", 1 if self.foothold else None),
            State("AtStep", 0 if self.foothold else None),
        )

    async def observe(self):
        return replace(await super().observe(), observed_entity_kinds=self.kinds)


@pytest.fixture
def empty_self(tmp_path):
    # Same relevant initial condition as the DEV window: Soul, no learned entries.
    path = tmp_path / "self"
    create(path, "周囲を観測し、地上で安全を保つ。", [])
    return path


def test_known_nearby_kind_is_readable_without_footing_or_model(empty_self):
    world = SeenWorld(("pig",), health=20, hunger=20, bread=0)
    backend = Trace()

    async def check(session):
        goals = session.execution.capability.goals
        assert session.perception.get("StepOpen").state.value is None
        assert "MOVE" in session.supported_operations
        assert set(goals) == {CURIOSITY_GOAL}
        first = goals[CURIOSITY_GOAL]
        assert first.strength == 0.1 and "pig" in first.description
        assert inspect(session, "runtime", {})["goals"] == [first.view()]
        assert list(session.execution.capability.candidates()) == []
        assert session.execution.cognition.context.compile(4096) is None

        for index, observed in enumerate((("pig",), (), ("pig",))):
            world.kinds = observed
            seq = world.publish()
            await until(lambda: session.perception.sequence == seq)
            if index == 2:
                # No SELECT ever considered this novelty. Reobservation
                # refreshes the evidence, but cannot create a passive action.
                assert goals[CURIOSITY_GOAL].sequence == seq
                assert goals[CURIOSITY_GOAL].observed_kind == "pig"
            else:
                assert goals[CURIOSITY_GOAL] is first
        assert goals[CURIOSITY_GOAL].sequence == seq

        world.kinds = ("pig", "fox", "cat")
        seq = world.publish()
        await until(lambda: session.perception.sequence == seq)
        second = goals[CURIOSITY_GOAL]
        assert second.sequence == seq and "fox" in second.description
        for observed in (("cat", "fox"), ("fox", "cat")):
            world.kinds = observed
            seq = world.publish()
            await until(lambda: session.perception.sequence == seq)
            assert goals[CURIOSITY_GOAL] is second
        assert session.execution.cognition.context.compile(4096) is None

    session, _ = exercise(empty_self, world, [], backend, check)
    assert backend.prompts == [] and session.execution.cognition.latest is None


@pytest.mark.parametrize("foothold", [None, 1])
def test_passive_interest_does_not_change_existing_prompts_or_priorities(tmp_path, foothold):
    def run(kind, index):
        root = tmp_path / str(index)
        create(root, "fixture", [])
        # Count as two existing weaker Goals; the passive 0.1 would change Top-K
        # if someone included it in ordinary candidate ranking.
        world = SeenWorld(kind, health=19, hunger=19, bread=1, foothold=foothold)
        class DeferEveryPage(Trace):
            async def select(self, prompt, identifiers):
                data = json.loads(prompt)
                self.prompts.append(data)
                return next(key for key in identifiers if data["options"][key] == "DEFER")
        backend = DeferEveryPage()
        session, _ = exercise(root, world, [], backend)
        assert backend.prompts
        options = [v["goal_id"] for v in backend.prompts[0]["options"].values() if v != "DEFER"]
        if foothold is None:
            assert set(options) == {"hunger:SATISFY_HUNGER:self", "recovery:RECOVER:self"}
        else:
            assert EXPLORATION_STEP in options
        assert all(any(value == "DEFER" for value in page["options"].values()) for page in backend.prompts)
        return backend.prompts[0], session

    before, _ = run((), 1)
    after, current = run(("pig",), 2)
    assert before == after
    assert CURIOSITY_GOAL in current.execution.capability.goals


def test_adapter_uses_only_distinct_positive_current_registry_evidence():
    def pos(x=0):
        return SimpleNamespace(x=x, y=64, z=0)

    def entity(eid, name, kind, x=2):
        return SimpleNamespace(
            entity_id=eid, name=name, entity_type=kind, distance=abs(x), position=pos(x)
        )

    snapshot = SimpleNamespace(
        actor=SimpleNamespace(entity_id=10),
        position=pos(),
        nearby_ready=True,
        nearby_entities=(
            entity(11, "pig", "animal"),
            entity(12, "pig", "animal"),
            entity(13, "fox", "mob"),
            entity(14, "player", "player"),
            entity(15, None, "mob"),
            entity(16, "unknown", "mob"),
            entity(17, "not a type", "mob"),
            entity(18, "wolf", None),
        ),
        nearby_entities_coverage=SimpleNamespace(truncated=False, max_distance=16, candidate_count=8),
    )
    assert _observed_entity_kinds(snapshot, tuple(_location(snapshot))) == ("pig", "fox")
    good = snapshot.nearby_entities
    mutations = (
        ("actor", None, ()),
        ("nearby_ready", False, ("pig", "fox")),
        ("nearby_entities", (*good, entity(10, "cat", "mob")), ("pig", "fox")),
        ("nearby_entities", (*good, entity(11, "cat", "mob")), ("pig", "fox")),
        ("nearby_entities", (*good, entity(98, "cat", "mob", x=17)), ("pig", "fox")),
        ("nearby_entities_coverage", SimpleNamespace(truncated=True, max_distance=16, candidate_count=9),
         ("pig", "fox")),
    )
    for field, value, expected in mutations:
        candidate = SimpleNamespace(**(vars(snapshot) | {field: value}))
        assert _observed_entity_kinds(candidate, tuple(_location(candidate))) == expected


@pytest.mark.parametrize(
    "kinds",
    [
        ("pig", "pig"),
        ("unknown",),
        ("player",),
        ("not a type",),
        tuple(f"mob_{i}" for i in range(17)),
        ["pig"],
    ],
)
def test_invalid_positive_entity_witnesses_are_rejected_before_publish(kinds):
    p = Perception("self", "session")
    with pytest.raises(ValueError):
        p.receive(
            Frame(
                "self",
                "session",
                1,
                1,
                (State("BodyHealth", 20),),
                observed_entity_kinds=kinds,
            )
        )
    assert p.sequence == -1


def test_scripted_native_spawn_traverses_the_exact_livebody_and_runtime_without_a_grant(
    empty_self, monkeypatch
):
    self_id = restore(empty_self).self_id
    journal = EffectJournal.create(empty_self / "world.sqlite3", self_id)
    config = replace(CONFIG, move="adjacent_once", life_view="v1")

    class Native(ScriptedChild):
        async def receive(self):
            row = await super().receive()
            if isinstance(row, MineflayerObservation):
                sample = row.snapshot
                pig = MineflayerEntityFact(
                    42,
                    "pig",
                    "animal",
                    1,
                    replace(sample.position, x=sample.position.x + 1),
                )
                cov = replace(sample.nearby_entities_coverage, candidate_count=1)
                return replace(
                    row,
                    snapshot=replace(
                        sample,
                        nearby_entities=(pig,),
                        nearby_entities_coverage=cov,
                        footing=None,
                    ),
                )
            return row

    child = Native(journal)
    child.started.config = config

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    body = LiveBody(config, journal=journal, operations=frozenset({"MOVE", "REST", "EAT"}))
    backend = Trace()

    async def run():
        stop, worker, session = await started(empty_self, backend, body)
        try:
            cap = session.execution.capability
            assert set(cap.goals) == {CURIOSITY_GOAL}
            assert "pig" in cap.goals[CURIOSITY_GOAL].description
            assert session.perception.get("StepOpen").state.value is None
            assert session.execution.cognition.context.compile(4096) is None
            child.emit("time")
            await until(lambda: session.perception.sequence == child.seq)
            assert backend.prompts == child.sent == [] and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
        assert child.process_returncode == 0

    asyncio.run(run())
