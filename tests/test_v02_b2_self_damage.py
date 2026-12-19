"""CPU-only incoming Self damage qualification, without a world or backend."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerEntityHurt,
    MineflayerSelfDamage,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_move import MoveHold
from relay_v02.perception import DamageEvent, Perception
from relay_v02.plugins import MockBackend
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records, setup


def line(seq=8, *, actor=(10, 1), source=7, seen=1, **fields):
    return json.dumps(dict(
        type="self_damage", session_id="native", seq=seq,
        actor=dict(zip(("entity_id", "spawn_seq"), actor, strict=True)),
        source_entity_id=source, source_seen_since=seen,
    ) | fields)


@pytest.mark.parametrize("fields", [
    dict(actor=(10, 0)), dict(actor=(10, True)), dict(source=10),
    dict(source=-1), dict(source=True), dict(seen=8), dict(actor=(10, 2), seen=1),
    dict(body_health=1), dict(witness="request:before"), dict(source=None), dict(seen=None),
])
def test_self_damage_requires_exact_binding_without_health_or_outgoing_receipt(fields):
    assert isinstance(parse_mineflayer_line(line()), MineflayerSelfDamage)
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(line(**fields))


def enqueue(child, **fields):
    child.seq += 1
    event = parse_mineflayer_line(line(child.seq, **fields))
    child.inbox.put_nowait(event)
    return event


def test_damage_generation_fences_are_not_state_or_action_in_the_live_reader(tmp_path, monkeypatch):
    body, child = setup(tmp_path / "self", monkeypatch, "hit", ["ATTACK"])
    p = Perception(body.journal.self_id, "session")
    pushed = []
    p.subscribe_frames(pushed.append)

    async def observe():
        frame = await asyncio.wait_for(body.observe(), 1)
        assert p.receive(frame)
        return frame

    async def case():
        await body.connect(p.self_id, p.session_id)
        try:
            for _ in range(3):
                assert (await observe()).damage is None
            previous_body = p.body_sequence
            previous_health = p.get("BodyHealth")
            previous_threat = p.get("Threat")
            child.seq += 1
            child.inbox.put_nowait(MineflayerEntityHurt("native", child.seq, 10, 7, 10))
            enqueue(child, source=8)
            assert (await observe()).damage == DamageEvent()
            first = enqueue(child)
            frame = await observe()
            assert frame.sequence == first.seq and frame.damage == DamageEvent(7, 1)
            assert frame.percepts == frame.speech == ()
            assert p.get("BodyHealth") is previous_health and p.get("Threat") is previous_threat
            assert p.body_sequence == previous_body
            assert not p.receive(frame) and len([f for f in pushed if f.damage]) == 2
            assert not body.channel.hurts

            child.emit("entity_renewed")
            renewed = await observe()
            enqueue(child)
            assert (await observe()).damage == DamageEvent()
            enqueue(child, seen=renewed.sequence)
            assert (await observe()).damage == DamageEvent(7, renewed.sequence)

            child.health = 0
            child.emit("death")
            assert (await observe()).body_change == "DIED"
            enqueue(child, seen=renewed.sequence)
            child.health = 20
            child.emit("respawn")
            enqueue(child, seen=renewed.sequence)
            child.emit("spawn")
            restored = await observe()
            assert restored.body_change == "RESTORED"
            assert not p.receive(replace(frame, session_id="previous", sequence=child.seq + 1))
            enqueue(child, actor=(10, 1), seen=restored.sequence)
            enqueue(child, actor=(10, restored.sequence), seen=restored.sequence)
            assert (await observe()).damage == DamageEvent(7, restored.sequence)
            assert len([f for f in pushed if f.damage]) == 5
            assert len(child.readers) == 1 and not child.sent and not child.probes
            assert body.journal.ready() and not records(body.journal)
        finally:
            await body.close()

    asyncio.run(case())


@pytest.mark.parametrize("fault", ["foreign", "repeated"])
def test_native_damage_cannot_cross_session_or_replay(tmp_path, monkeypatch, fault):
    body, child = setup(tmp_path / "self", monkeypatch, "hit", ["ATTACK"])

    async def case():
        await body.connect(body.journal.self_id, "session")
        try:
            for _ in range(3):
                await body.observe()
            if fault == "foreign":
                enqueue(child, session_id="previous")
            else:
                event = enqueue(child)
                assert (await body.observe()).damage == DamageEvent(7, 1)
                child.inbox.put_nowait(event)
            with pytest.raises(MoveHold, match="native session or sequence changed"):
                await asyncio.wait_for(body.observe(), 1)
            assert not body.channel.live and not child.sent
        finally:
            await body.close()

    asyncio.run(case())


@pytest.mark.parametrize("mode", ["hit", "unattributed"])
def test_incoming_damage_never_settles_an_outgoing_attack(tmp_path, monkeypatch, mode):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, mode, ["ATTACK"])
    original_attack = child.send_attack_entity

    async def case():
        subscribed = asyncio.Event()

        async def with_damage(*args, **kwargs):
            await subscribed.wait()
            enqueue(child)
            await original_attack(*args, **kwargs)

        child.send_attack_entity = with_damage
        stop, worker, session = await started(root, MockBackend(), body)
        frames = []
        session.perception.subscribe_frames(frames.append)
        subscribed.set()
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            (end,) = events(session, "RUN_ENDED")
            (damage,) = [frame for frame in frames if frame.damage is not None]
            ((operation, target, state, _),) = records(body.journal)
            assert child.sent == ["attack"] and (operation, target) == ("ATTACK", "7:1")
            if mode == "hit":
                trace = end["native_evidence"]
                assert trace["before"] < damage.sequence < trace["ack"] < trace["after"]
                assert (state, end["outcome"], end["reason"]) == (
                    "OBSERVED", "SUCCESS", "OBSERVED_HIT"
                )
            else:
                assert (state, end["outcome"], end["reason"]) == (
                    "PREPARED_UNRESOLVED", "UNKNOWN", "HOLD"
                )
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


@pytest.mark.parametrize("pinned", [True, False])
def test_damage_is_observed_on_pinned_body_without_an_outgoing_attack_capability(
    tmp_path, monkeypatch, pinned
):
    body, child = setup(tmp_path / "self", monkeypatch, "hit", ["REST"])
    if not pinned:
        child.started.config = body.config = replace(body.config, version="1.21.7")

    async def case():
        assert await body.connect(body.journal.self_id, "session") == {"REST"}
        try:
            for _ in range(3):
                await body.observe()
            stamp = enqueue(child, source=None, seen=None)
            child.emit("health")
            frame = await asyncio.wait_for(body.observe(), 1)
            if pinned:
                assert frame.sequence == stamp.seq and frame.damage == DamageEvent()
            else:
                assert frame.sequence == child.seq and frame.damage is None
            assert not child.sent
        finally:
            await body.close()

    asyncio.run(case())


@pytest.mark.parametrize("source", [(None, None), (7, 1)])
def test_ordinary_select_sees_damage_without_making_the_nearest_npc_an_observed_source(
    tmp_path, monkeypatch, source
):
    class Defer(MockBackend):
        def __init__(self):
            self.prompts = []

        async def select(self, prompt, identifiers):
            decoded = json.loads(prompt)
            self.prompts.append(decoded)
            return next(key for key in identifiers if decoded["options"][key] == "DEFER")

    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])
    backend = Defer()

    async def case():
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: session.execution.defers == 1)
            assert "recent_damage" not in backend.prompts[0]
            stamp = enqueue(child, source=source[0], seen=source[1])
            await session.perception.wait_through(stamp.seq)
            assert not session.execution.pending.is_set() and len(backend.prompts) == 1
            # A normal meter change, not the damage occurrence, requests SELECT.
            child.health = 19
            child.emit("health")
            await until(lambda: session.execution.defers == 2)
            prompt = backend.prompts[-1]
            assert prompt["options"]["A"]["skill"]["target"] == "7:1"
            assert prompt["recent_damage"] == {
                "frame_sequence": stamp.seq,
                "observed_source": "7:1" if source[0] is not None else None,
            }
            child.health = 18
            child.emit("health")
            await until(lambda: session.execution.defers == 3)
            assert "recent_damage" not in backend.prompts[-1] and not child.sent
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())
