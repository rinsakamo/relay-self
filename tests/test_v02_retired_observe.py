"""Typed old-body observe refusals cannot settle an effect or admit another body."""

import asyncio
import json
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerActor,
    MineflayerAdapterProtocolError,
    MineflayerCommandError,
    MineflayerRetiredObserve,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_move import MoveHold
from adapters.mineflayer.v02_native import NativeChannel
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_move import ScriptedChild
from test_v02_observed_steps import CONFIGURED
from test_v02_runtime_body_retirement import ChooseTwice, RetiringChild, archived


def wire(seq, key, actor, death, **fields):
    return dict(
        type="retired_observe",
        session_id="native",
        seq=seq,
        request_id=key,
        actor=dict(entity_id=actor.entity_id, spawn_seq=actor.spawn_seq),
        death_seq=death,
        capture=fields.pop("capture", "BOUND_OLD"),
        **fields,
    )


def reject(child, key, actor, death, **fields):
    child.seq += 1
    event = parse_mineflayer_line(json.dumps(wire(child.seq, key, actor, death, **fields)))
    child.inbox.put_nowait(event)
    return event


@pytest.mark.parametrize(
    "change", ["actor", "future", "wrong-id", "extra", "boolean", "scope-order"]
)
def test_strict_retired_observe_codec(change):
    row = wire(6, "old:before", MineflayerActor(10, 1), 3)
    assert isinstance(parse_mineflayer_line(json.dumps(row)), MineflayerRetiredObserve)
    if change == "actor":
        row["actor"]["spawn_seq"] = 0
    elif change == "future":
        row["death_seq"] = 7
    elif change == "wrong-id":
        row["request_id"] = "has space"
    elif change == "extra":
        row["effect"] = "clear_controls"
    elif change == "boolean":
        row["death_seq"] = True
    else:
        row["actor"]["spawn_seq"] = 4
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(row))


async def fixture(*, late=False, prior_health=False):
    child = ScriptedChild(None)
    channel = NativeChannel(child)
    channel.accept(await channel.read())
    actor = channel.actor
    sent = []

    async def delayed(key, **fields):
        sent.append(key)

    child.send_observe = delayed
    if late:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.01):
                await channel.probe(channel.epoch, "old:before")
        pending = None
    else:
        pending = asyncio.create_task(channel.probe(channel.epoch, "old:before"))
        await until(lambda: sent == ["old:before"])
    child.health = 0
    if prior_health:
        child.emit("health")
        assert (await channel.read()).kind == "health"
    child.emit("death")
    death = child.seq
    assert (await channel.read()).kind == "death"
    if pending is not None:
        with pytest.raises(MoveHold):
            await pending
    child.emit("respawn")
    assert (await channel.read()).kind == "respawn"
    child.health = 20
    child.emit("spawn")
    channel.accept(await channel.read())
    return child, channel, actor, death, sent


@pytest.mark.parametrize("capture", ["BOUND_OLD", "DEAD_UNBOUND"])
@pytest.mark.parametrize(
    "late,prior_health", [(False, False), (False, True), (True, False), (True, True)]
)
def test_correlated_refused_old_read_does_not_steal_current_probe(late, prior_health, capture):
    async def run():
        child, channel, old, death, sent = await fixture(late=late, prior_health=prior_health)
        pending = asyncio.create_task(channel.probe(channel.epoch, "current:before"))
        await until(lambda: sent[-1] == "current:before")
        reject(child, "old:before", old, death, capture=capture)
        child.emit("probe", "current:before")
        row = await channel.read()
        assert row.request_id == "current:before" and not pending.done()
        channel.accept(row)
        assert await pending is row and not channel._retired_probes and channel.live
        assert channel.epoch == 2 and channel.actor != old
        reject(child, "old:before", old, death)
        with pytest.raises(MoveHold, match="unmatched retired native observation"):
            await channel.read()
        assert not channel.live

    asyncio.run(run())


@pytest.mark.parametrize(
    "change", ["request", "actor", "death", "session", "legacy", "actual-old-probe"]
)
def test_unmatched_message_retains_strict_behavior(change):
    async def run():
        child, channel, old, death, _ = await fixture()
        if change == "legacy":
            child.seq += 1
            child.inbox.put_nowait(
                MineflayerCommandError("native", child.seq, "retired_body_command")
            )
            # The receive-only body, not NativeChannel, treats legacy errors as fatal.
            assert isinstance(await channel.read(), MineflayerCommandError)
            assert "old:before" in channel._retired_probes
            return
        if change == "actual-old-probe":
            child.emit("probe", "old:before")
        else:
            event = reject(
                child,
                "foreign" if change == "request" else "old:before",
                MineflayerActor(11, 1) if change == "actor" else old,
                death + 1 if change == "death" else death,
            )
            if change == "session":
                assert child.inbox.get_nowait() is event
                child.inbox.put_nowait(replace(event, session_id="different"))
        with pytest.raises(MoveHold):
            await channel.read()
        assert not channel.live

    asyncio.run(run())


class RetiredReadChild(RetiringChild):
    def __init__(self, journal, when, proven):
        self.when, self.proven, self.once = when, proven, False
        self.body_bound = {}
        super().__init__(journal, "normal")

    async def send_bound(self, actor, send, key, **fields):
        self.body_bound[key] = actor
        await send(key, **fields)

    async def send_observe(self, key, **fields):
        matches = key.endswith(":before") if self.when == "before" else ":after:" in key
        if self.once or not matches:
            return await super().send_observe(key, **fields)
        self.once = True
        self.probes.append(key)
        self.site = None
        old = MineflayerActor(10, self.admitted_spawn)
        self.emit("death")
        death = self.seq
        self.fence = (
            dict(entity_id=10, spawn_seq=old.spawn_seq, death_seq=death) if self.proven else None
        )
        self.emit("respawn")
        self.emit("spawn")
        self.fence = None
        assert self.body_bound[key] == old
        reject(self, key, self.body_bound[key], death, capture="WIRE_BOUND")
        self.new_grant()


@pytest.mark.parametrize("when,proven", [("before", True), ("after", True), ("after", False)])
def test_real_runtime_continues_only_with_existing_authority_contract(
    tmp_path, monkeypatch, when, proven
):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore", []))

    async def run():
        child = RetiredReadChild(journal, when, proven)

        async def launch(*args, **fields):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        world = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
        stop, worker, session = await started(root, ChooseTwice(), world, explore_regions=False)
        try:
            await until(lambda: child.once)
            await session.perception.wait_through(child.seq)
            assert (
                session.perception.body_available
                and world.channel.live
                and not world.channel._retired_probes
            )
            if proven:
                await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
                assert events(session, "RUN_ENDED")[-1]["outcome"] == "SUCCESS"
                assert journal.ready() and not world._hold
                if when == "after":
                    assert archived(journal)[0][1:3] == ("UNKNOWN", "BODY_RETIRED")
                else:
                    assert not archived(journal) and child.starts == 1
            else:
                await until(lambda: world._hold)
                assert not journal.ready() and not archived(journal)
                assert child.starts == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())


@pytest.mark.parametrize("after_health_zero", [False, True])
def test_foreign_world_death_cannot_correlate_old_read(after_health_zero):
    from relay_v02.observations import ObservedBlock, ObservedObjects

    async def run():
        child = ScriptedChild(None)
        channel = NativeChannel(child)
        channel.accept(await channel.read())
        actor = channel.actor
        scopes = (
            ObservedObjects("minecraft:overworld", 1, (ObservedBlock(0, 63, 0, "stone"),), ()),
            ObservedObjects("minecraft:the_nether", 2, (ObservedBlock(0, 63, 0, "stone"),), ()),
        )

        def emit(kind, index):
            child.emit(kind)
            row = child.inbox.get_nowait()
            child.inbox.put_nowait(
                replace(row, snapshot=replace(row.snapshot, observed_objects=scopes[index]))
            )

        emit("health", 0)
        channel.accept(await channel.read())

        async def delayed(key):
            pass

        child.send_observe = delayed
        pending = asyncio.create_task(channel.probe(channel.epoch, "old:before"))
        await until(lambda: channel._waiting is not None)
        # A positive live new-world observation contradicts the admitted world.
        emit("health", 1)
        channel.accept(await channel.read())
        child.health = 0
        if after_health_zero:
            child.emit("health")
            await channel.read()
        child.emit("death")
        death = child.seq
        await channel.read()
        with pytest.raises(MoveHold):
            await pending
        reject(child, "old:before", actor, death)
        with pytest.raises(MoveHold, match="unmatched retired native observation"):
            await channel.read()

    asyncio.run(run())


@pytest.mark.parametrize("owned", [True, False])
def test_dead_unbound_read_refusal_before_respawn_requires_host_tombstone(owned):
    async def run():
        child = ScriptedChild(None)
        channel = NativeChannel(child)
        channel.accept(await channel.read())
        actor = channel.actor

        async def delayed(key):
            pass

        child.send_observe = delayed
        pending = asyncio.create_task(channel.probe(channel.epoch, "old:before"))
        await until(lambda: channel._waiting is not None)
        child.health = 0
        child.emit("death")
        death = child.seq
        await channel.read()
        with pytest.raises(MoveHold):
            await pending
        reject(
            child, "old:before" if owned else "unowned:before", actor, death, capture="DEAD_UNBOUND"
        )
        child.emit("respawn")
        if not owned:
            with pytest.raises(MoveHold, match="unmatched retired native observation"):
                await channel.read()
        else:
            assert (await channel.read()).kind == "respawn"
            child.health = 20
            child.emit("spawn")
            channel.accept(await channel.read())
            assert channel.live and channel.epoch == 2 and not channel._retired_probes

    asyncio.run(run())


def test_real_process_pipe_bound_actor_and_no_ambient_leak():
    from types import SimpleNamespace

    class Pipe:
        def __init__(self):
            self.rows = []

        def write(self, data):
            self.rows.append(json.loads(data))

        async def drain(self):
            await asyncio.sleep(0)

    async def run():
        pipe = Pipe()
        session = MineflayerProcessSession(SimpleNamespace(stdin=pipe, stdout=True, returncode=None))
        actor = MineflayerActor(10, 101)
        await asyncio.gather(
            session.send_bound(actor, session.send_observe, "run:before"),
            session.send_observe("legacy"),
        )
        await session.send_bound(actor, session.send_clear_controls, "run:stop", witness="run:before")
        await session.send_observe("later")
        assert pipe.rows == [
            {"type": "observe", "request_id": "run:before", "body_actor": {"entity_id": 10, "spawn_seq": 101}},
            {"type": "observe", "request_id": "legacy"},
            {"type": "effect", "effect": "clear_controls", "action_id": "run:stop",
             "witness": "run:before", "body_actor": {"entity_id": 10, "spawn_seq": 101}},
            {"type": "observe", "request_id": "later"},
        ]

    asyncio.run(run())


@pytest.mark.parametrize("after_spawn", [False, True])
@pytest.mark.parametrize("late", [False, True])
def test_exact_wire_bound_effect_refusal_drains_old_response_never_settles_current(after_spawn, late):
    from adapters.mineflayer.python_protocol import MineflayerRetiredEffect

    async def run():
        child = ScriptedChild(None)
        channel = NativeChannel(child)
        channel.accept(await channel.read())
        old = channel.actor
        sent = []

        async def send(key, **fields):
            sent.append(key)

        if late:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(.001):
                    await channel.exchange(channel.epoch, "old:start", "set_control", send)
        else:
            pending = asyncio.create_task(channel.exchange(channel.epoch, "old:start", "set_control", send))
            await until(lambda: sent == ["old:start"])
        child.health = 0
        child.emit("death")
        death = child.seq
        await channel.read()
        if not late:
            with pytest.raises(MoveHold):
                await pending
        assert channel._retired_effects[("old:start", "set_control")][0] == old
        child.emit("respawn")
        await channel.read()
        if after_spawn:
            child.health = 20
            child.emit("spawn")
            channel.accept(await channel.read())
            new = asyncio.create_task(channel.probe(channel.epoch, "new:before"))
            await until(lambda: "new:before" in child.probes)
            # Delay independently emulated exact current response until after old refusal.
            row = child.inbox.get_nowait()
        child.seq += 1
        refusal = dict(type="retired_effect", session_id="native", seq=child.seq, action_id="old:start",
                       effect="set_control", actor=dict(entity_id=old.entity_id, spawn_seq=old.spawn_seq),
                       death_seq=death, capture="WIRE_BOUND")
        parsed = parse_mineflayer_line(json.dumps(refusal))
        assert isinstance(parsed, MineflayerRetiredEffect)
        child.inbox.put_nowait(parsed)
        if after_spawn:
            child.seq += 1
            child.inbox.put_nowait(replace(row, seq=child.seq))
            observed = await channel.read()
            channel.accept(observed)
            assert await new is observed
        else:
            child.health = 20
            child.emit("spawn")
            channel.accept(await channel.read())
        assert channel.live and channel.epoch == 2 and not channel._retired_effects
        assert channel._last_probe is None or channel._last_probe.request_id == "new:before"
        child.seq += 1
        child.inbox.put_nowait(replace(parsed, seq=child.seq))
        with pytest.raises(MoveHold, match="unmatched retired native effect"):
            await channel.read()

    asyncio.run(run())


@pytest.mark.parametrize("field,value", [
    ("capture", "BOUND_OLD"), ("death_seq", 1), ("effect", "probe"), ("effect", []), ("action_id", "bad id"),
])
def test_retired_effect_codec_rejects_nonproof_fields(field, value):
    raw = dict(type="retired_effect", session_id="native", seq=9, action_id="r:start",
               effect="set_control", actor=dict(entity_id=2, spawn_seq=2), death_seq=5, capture="WIRE_BOUND")
    raw[field] = value
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(raw))


@pytest.mark.parametrize("change", ["actor", "effect", "request", "death", "session", "not-refusal", "restart"])
def test_unidentified_old_effect_failure_does_not_become_safe_retirement(change):
    async def run():
        child = ScriptedChild(None)
        channel = NativeChannel(child)
        channel.accept(await channel.read())
        old = channel.actor

        async def send(key):
            pass

        pending = asyncio.create_task(channel.exchange(channel.epoch, "old:start", "set_control", send))
        await until(lambda: channel._waiting is not None)
        child.health = 0
        child.emit("death")
        death = child.seq
        await channel.read()
        with pytest.raises(MoveHold):
            await pending
        child.emit("respawn")
        await channel.read()
        child.health = 20
        child.emit("spawn")
        channel.accept(await channel.read())
        child.seq += 1
        raw = dict(type="retired_effect", session_id="native", seq=child.seq, action_id="old:start",
                   effect="set_control", actor=dict(entity_id=old.entity_id, spawn_seq=old.spawn_seq),
                   death_seq=death, capture="WIRE_BOUND")
        if change == "actor":
            raw["actor"]["entity_id"] = old.entity_id + 1
        elif change == "effect":
            raw["effect"] = "clear_controls"
        elif change == "request":
            raw["action_id"] = "other:start"
        elif change == "death":
            raw["death_seq"] += 1
        elif change == "session":
            raw["session_id"] = "other-native"
        elif change == "not-refusal":
            raw = dict(type="effect_result", session_id="native", seq=child.seq,
                       action_id="old:start", effect="set_control", result="applied", error=None)
        elif change == "restart":
            # Invalidation/restart never inherits an old tombstone.
            channel.invalidate()
        child.inbox.put_nowait(parse_mineflayer_line(json.dumps(raw)))
        with pytest.raises(MoveHold):
            await channel.read()
        assert not channel.live

    asyncio.run(run())
