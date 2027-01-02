"""Actual NativeChannel/checked effect path with a synthetic game child."""

import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal, perform_effect, visible_attack_mobs
from adapters.mineflayer.v02_move import MoveHold
from adapters.mineflayer.v02_native import NativeChannel
from relay_v02.plugins import Ref
from test_v02_b2_live_effects import GameChild, records


class AnimalChild(GameChild):
    async def receive(self):
        item = await super().receive()
        if isinstance(item, MineflayerObservation) and item.snapshot.nearby_entities:
            animal = replace(item.snapshot.nearby_entities[0], name="pig", entity_type="animal", distance=2)
            other = replace(animal, entity_id=8, name="cow", distance=1)
            scope = replace(item.snapshot.nearby_entities_coverage, candidate_count=2)
            item = replace(item, snapshot=replace(
                item.snapshot, nearby_entities=(other, animal), nearby_entities_coverage=scope,
            ))
        return item


@pytest.mark.parametrize("mode", ["hit", "hit-then-gone", "replacement", "raw-hurt", "foreign-witness", "actor-replaced"])
def test_attack_selected_non_nearest_animal_uses_same_witness_and_proof(tmp_path, mode):
    async def case():
        journal = EffectJournal.create(tmp_path / "world.sqlite3", "self")
        child = AnimalChild(journal, mode)
        channel = NativeChannel(child)
        channel.accept(await channel.read())
        assert channel.mob is None
        assert channel.attack_mobs == {7: ("pig", "animal", 1), 8: ("cow", "animal", 1)}
        ref = Ref(journal.self_id, "session", "run", "request")

        async def reader():
            while True:
                row = await channel.read()
                if isinstance(row, MineflayerObservation):
                    channel.accept(row)

        task = asyncio.create_task(reader())
        try:
            attack = perform_effect(
                channel, journal, ref, "ATTACK", "7:1",
                lambda row: channel.attack_mobs.get(7) == ("pig", "animal", 1),
            )
            if mode in ("hit", "hit-then-gone"):
                result = await asyncio.wait_for(attack, 2)
                assert (result.outcome, result.reason) == ("SUCCESS", "OBSERVED_HIT")
                assert journal.ready()
            else:
                with pytest.raises(MoveHold):
                    await asyncio.wait_for(attack, 2)
                assert not journal.ready()
            assert child.sent == ["attack"]
            assert records(journal)[0][:2] == ("ATTACK", "7:1")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(case())


def test_attack_mob_filter_excludes_protected_player_unknown_and_item(tmp_path):
    async def case():
        child = AnimalChild(EffectJournal.create(tmp_path / "world.sqlite3", "self"), "hit")
        frame = await child.receive()
        pig = frame.snapshot.nearby_entities[1]
        for bad in (
            replace(pig, protected=True), replace(pig, entity_type="player"),
            replace(pig, entity_type="other", name="item"),
            replace(pig, name="unknown"), replace(pig, distance=4),
        ):
            row = replace(frame, snapshot=replace(
                frame.snapshot, nearby_entities=(bad,),
                nearby_entities_coverage=replace(frame.snapshot.nearby_entities_coverage, candidate_count=1),
            ))
            assert visible_attack_mobs(row) == ()

    asyncio.run(case())


def test_confirmed_birth_preserves_attack_identity_across_range_and_renewal(tmp_path):
    async def case():
        child = AnimalChild(EffectJournal.create(tmp_path / "world.sqlite3", "self"), "hit")
        channel = NativeChannel(child)
        first = await channel.read()
        pig = replace(first.snapshot.nearby_entities[1], born_seq=1)
        def observe(seq, kind, row):
            channel._last = seq
            channel.accept(replace(first, seq=seq, kind=kind, snapshot=replace(first.snapshot,
                nearby_entities=(row,), nearby_entities_coverage=replace(first.snapshot.nearby_entities_coverage,candidate_count=1))))
        observe(1,"spawn",pig)
        assert channel.attack_mobs[7][2] == 1
        observe(2,"entities",replace(pig,distance=4))
        assert 7 not in channel.attack_mobs
        observe(3,"entities",pig)
        assert channel.attack_mobs[7][2] == 1
        observe(4,"entity_renewed",pig)
        assert channel.attack_mobs[7][2] == 1
        observe(5,"entities",replace(pig,born_seq=0))
        assert 7 not in channel.attack_mobs
        observe(6,"entities",replace(pig,born_seq=5))
        assert channel.attack_mobs[7][2] == 5

    asyncio.run(case())


@pytest.mark.parametrize("mode", ["ordinary", "stop", "counter", "counter_stale"])
def test_live_body_same_mob_repeat_waits_before_fresh_witness(tmp_path, monkeypatch, mode):
    from adapters.mineflayer import v02_live
    from adapters.mineflayer.process_session import MineflayerProcessSession
    from adapters.mineflayer.python_protocol import MineflayerEntityHurt
    from adapters.mineflayer.v02_live import LiveBody
    from test_v02_a2 import until
    from test_v02_b2_live_move import CONFIG

    async def scenario():
        journal = EffectJournal.create(tmp_path / "world.sqlite3", "self")
        child = AnimalChild(journal, "hit")
        sent = []
        stop = asyncio.Event()
        interval = 10 if mode.startswith("counter") else 0.06

        async def attack(key, *, witness, entity_id, seen_since):
            assert entity_id == 7 and seen_since == 1
            assert witness == child.probes[-1]
            assert sum(row[2] == "PREPARED_UNRESOLVED" for row in records(journal)) == 1
            sent.append(asyncio.get_running_loop().time())
            child.ack(key, "attack_entity")
            child.seq += 1
            child.inbox.put_nowait(MineflayerEntityHurt(
                "native", child.seq, 7, 10, 10, witness,
            ))

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(child, "send_attack_entity", attack)
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_live, "_ATTACK_REPEAT_SECONDS", interval)
        body = LiveBody(CONFIG, journal=journal, operations=frozenset({"ATTACK"}))
        body.bind_action_stop(stop.is_set)
        await body.connect("self", "session")

        async def reader():
            while True:
                await body.observe()

        task = asyncio.create_task(reader())
        try:
            await until(lambda: body.channel is not None and 7 in body.channel.attack_mobs)
            result = await body.operate("ATTACK", "7:1", Ref("self", "session", "run1", "one"))
            assert (result.outcome, result.reason) == ("SUCCESS", "OBSERVED_HIT")
            ref = Ref("self", "session", "run2", "two")
            if mode.startswith("counter"):
                # Actual Native writer + durable readback, not an L1
                # policy mock. Reflex may issue without waiting out the
                # preceding ordinary attack's artificial pacing interval.
                second = await asyncio.wait_for(body.operate_counterattack(
                    "7:1", ref, lambda: mode == "counter"), 1)
                if mode == "counter":
                    assert second.reason == "OBSERVED_HIT" and len(sent) == 2
                    assert sent[1] - sent[0] < interval
                    assert len(records(journal)) == 2
                else:
                    assert second.reason == "STALE_TARGET" and len(sent) == 1
                    assert len(records(journal)) == 1
            else:
                done = asyncio.create_task(body.operate("ATTACK", "7:1", ref))
                await asyncio.sleep(0)
                assert len(sent) == 1 and len(records(journal)) == 1 and journal.ready()
                if mode == "stop":
                    stop.set()
                second = await asyncio.wait_for(done, 1)
                if mode == "stop":
                    assert second.reason == "STOPPING_BEFORE_START" and len(sent) == 1
                    assert len(records(journal)) == 1
                else:
                    assert second.reason == "OBSERVED_HIT" and len(sent) == 2
                    assert sent[1] - sent[0] >= interval
                    assert len(records(journal)) == 2
            assert journal.ready()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await body.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("nearby_ready", [True, False])
def test_live_body_same_mob_range_loss_is_unissued_readback_not_effect(tmp_path, monkeypatch, nearby_ready):
    from adapters.mineflayer import v02_live
    from adapters.mineflayer.process_session import MineflayerProcessSession
    from adapters.mineflayer.python_protocol import MineflayerEntityHurt
    from adapters.mineflayer.v02_live import LiveBody
    from relay_v02.plugins import AttackPreflightRefusal
    from test_v02_a2 import until
    from test_v02_b2_live_move import CONFIG

    class EscapingAnimal(AnimalChild):
        escaped = False

        async def receive(self):
            row = await super().receive()
            if self.escaped and isinstance(row, MineflayerObservation):
                entities = tuple(replace(entity, distance=3.5) if entity.entity_id == 7 else entity
                                 for entity in row.snapshot.nearby_entities)
                row = replace(row, snapshot=replace(row.snapshot, nearby_entities=entities,
                                                     nearby_ready=nearby_ready))
            return row

    async def scenario():
        journal = EffectJournal.create(tmp_path / "world.sqlite3", "self")
        child = EscapingAnimal(journal, "hit")
        sent = []

        async def attack(key, *, witness, entity_id, seen_since):
            assert entity_id == 7 and seen_since == 1
            sent.append(key)
            child.ack(key, "attack_entity")
            child.seq += 1
            child.inbox.put_nowait(MineflayerEntityHurt("native", child.seq, 7, 10, 10, witness))

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(child, "send_attack_entity", attack)
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_live, "_ATTACK_REPEAT_SECONDS", 0.06)
        body = LiveBody(CONFIG, journal=journal, operations=frozenset({"ATTACK"}))
        await body.connect("self", "session")

        async def reader():
            while True:
                await body.observe()

        task = asyncio.create_task(reader())
        try:
            await until(lambda: body.channel is not None and 7 in body.channel.attack_mobs)
            first = await body.operate("ATTACK", "7:1", Ref("self", "session", "run1", "one"))
            assert first.reason == "OBSERVED_HIT"
            next_ref = Ref("self", "session", "run2", "two")
            second = asyncio.create_task(body.operate("ATTACK", "7:1", next_ref))
            child.escaped = True
            child.emit("entities")
            await until(lambda: 7 not in body.channel.attack_mobs)
            lost_seq = body.channel.latest.seq
            refused = await asyncio.wait_for(second, 1)
            assert refused.reason == "STALE_TARGET" and refused.sequence is None
            if nearby_ready:
                assert isinstance(refused, AttackPreflightRefusal)
                assert (refused.ref, refused.native_session, refused.target, refused.observed_sequence) == (
                    next_ref, body.native_session, "7:1", lost_seq)
            else:
                assert not isinstance(refused, AttackPreflightRefusal)
            assert len(sent) == len(records(journal)) == 1 and journal.ready()
            assert not any(key.startswith("two:") for key in child.probes)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await body.close()

    asyncio.run(scenario())
