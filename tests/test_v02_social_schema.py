"""SC12: ordinary Runtime sees silent company without treating it as speech."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer import v02_live
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerActor,
    MineflayerEntityFact,
    MineflayerObservation,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from relay_v02.chat import Speech
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockBackend
from relay_v02.storage import create, restore
from test_mineflayer_process_session import observation_line
from test_v02_b1_stop import started
from test_v02_b2_live_move import CONFIG, ScriptedChild
from test_v02_curiosity_question import publish

GOAL_ID = "social:SEEK_COMPANY:nearby"


class QuietBackend(MockBackend):
    def __init__(self):
        self.selects = []

    def begin_select(self, prompt, identifiers):
        self.selects.append(json.loads(prompt))
        return super().begin_select(prompt, identifiers)


def with_entities(snapshot, rows, *, truncated=False, ready=True):
    coverage = replace(
        snapshot.nearby_entities_coverage,
        candidate_count=(len(rows) + int(truncated)),
        truncated=truncated,
    )
    return replace(snapshot, nearby_ready=ready, nearby_entities=rows,
                   nearby_entities_coverage=coverage)


def entity(snapshot, type_, *, id_=39, distance=1, offset=1):
    return MineflayerEntityFact(
        id_, "private-test-username", type_, distance,
        replace(snapshot.position, x=snapshot.position.x + offset),
    )


def test_live_runtime_social_goal_is_not_a_reply_target_or_extra_model_call(tmp_path, monkeypatch):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))

    class Native(ScriptedChild):
        type_ = None
        ready = True
        name = "private-test-username"

        async def receive(self):
            row = await super().receive()
            if not isinstance(row, MineflayerObservation):
                return row
            s = row.snapshot
            rows = (replace(entity(s, self.type_), name=self.name),) if self.type_ is not None else ()
            return replace(row, snapshot=with_entities(s, rows, ready=self.ready))

    child = Native(journal)

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    body = v02_live.LiveBody(CONFIG, journal=journal, operations=frozenset({"REST"}))

    async def case():
        backend = QuietBackend()
        stop, worker, session = await started(root, backend, body)
        cap = session.execution.capability
        try:
            assert GOAL_ID not in cap.goals
            child.type_ = "player"
            await publish(session, child)
            goal = cap.goals[GOAL_ID]
            assert goal.advisory is True
            assert goal.speech is None
            assert list(cap.candidates()) == []
            assert "private-test-username" not in json.dumps(goal.view(), ensure_ascii=False)
            await publish(session, child)
            assert cap.goals[GOAL_ID] is goal
            child.ready = False  # Loss of readback is not absence.
            await publish(session, child)
            assert cap.goals[GOAL_ID] is goal
            child.ready = True
            child.type_, child.name = "other", "unknown"  # Real pinned native fallback.
            await publish(session, child)
            assert cap.goals[GOAL_ID] is goal
            child.type_, child.name = None, "private-test-username"
            await publish(session, child)
            assert GOAL_ID not in cap.goals
            child.type_ = "player"
            await publish(session, child)
            assert cap.goals[GOAL_ID].sequence > goal.sequence
            assert backend.selects == child.probes == child.sent == []
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
        assert "private-test-username" not in json.dumps(restore(root).continuity.history)

    asyncio.run(case())


def test_projection_requires_another_native_player_not_a_name_or_foreign_sample():
    s = replace(parse_mineflayer_line(observation_line().decode()).snapshot, actor=MineflayerActor(10, 1))
    player = entity(s, "player")
    many = tuple(entity(s, "player", id_=40 + i) for i in range(16))
    for view, expected in (
        (with_entities(s, (player,)), True),
        (with_entities(s, (replace(player, name=None),)), True),
        (with_entities(s, (replace(player, name="player", entity_type="animal"),)), False),
        (with_entities(s, ()), False),
        (with_entities(s, (entity(s, "unknown"),)), None),
        (with_entities(s, (replace(player, name="unknown", entity_type="other"),)), None),
        (with_entities(s, (replace(player, name="item", entity_type="other"),)), False),

        (with_entities(s, (entity(s, None),)), None),
        (with_entities(s, (player,), ready=False), None),
        (with_entities(s, (player, player)), None),
        (with_entities(s, (entity(s, "player", id_=10),)), None),
        (with_entities(s, (entity(s, "player", offset=17),)), None),
        (with_entities(s, (entity(s, "player", distance=17),)), None),
        (with_entities(s, many, truncated=True), None),
        (with_entities(replace(s, actor=None), (player,)), None),
    ):
        assert v02_live._observed_player_presence(view, tuple(v02_live._location(view))) is expected


def test_only_accepted_body_evidence_updates_social_goal_without_a_speech_route():
    from relay_v02.social import SocialSchema

    events = []
    perception = Perception("self", "session")
    perception.subscribe_frames(SocialSchema(events.append).observe)
    first = Frame("self", "session", 10, 100, (State("BodyHealth", 20),))
    assert perception.receive(first)
    speech = Speech(1, "同じ場所にいるよ", "some-player", "mock-route")
    with pytest.raises(ValueError, match="player presence"):
        perception.receive(replace(first, sequence=11, speech=(speech,), observed_player_presence=True))
    assert perception.receive(Frame("self", "session", 11, 100, (), (speech,)))
    assert not events
    assert not perception.receive(replace(first, session_id="foreign", sequence=50,
                                         observed_player_presence=True))
    assert perception.receive(replace(first, sequence=12, observed_player_presence=True))
    assert not perception.receive(replace(first, observed_player_presence=False))
    assert perception.receive(replace(first, sequence=13))
    assert perception.receive(replace(
        first, sequence=14, percepts=(State("BodyHealth", 0),), body_change="DIED",
    ))
    assert not perception.receive(replace(first, sequence=15, observed_player_presence=True))
    assert perception.receive(replace(
        first, sequence=16, body_change="RESTORED", observed_player_presence=True,
    ))
    assert [(row.goal_id, row.strength, row.sequence, row.speech) for row in events] == [
        (GOAL_ID, 0.1, 12, None), (GOAL_ID, 0.0, 14, None), (GOAL_ID, 0.1, 16, None),
    ]
