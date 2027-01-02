"""Retire uncertain physical results only when the exact old writer ended."""

import asyncio
import sqlite3
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession, NativeShutdownReceipt
from adapters.mineflayer.python_protocol import (
    MineflayerEffectRelease,
    MineflayerEffectResult,
    MineflayerObservation,
)
from adapters.mineflayer.v02_creation import PlaceCell
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_move import MoveHold
from relay_v02.minecraft_dev import DevStartup
from relay_v02.plugins import MockBackend
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_creation import CreateChild
from test_v02_retirement_ledger import ACTOR, REF, archive, observation


def clean(session="native", ack=20):
    return NativeShutdownReceipt(session, ack, ack + 1, True, True, 0, False)


@pytest.mark.parametrize("table,operation", [("moves", "MOVE"), ("effects", "PLACE"),
                                               ("effects", "DIG"), ("effects", "EAT")])
def test_exact_native_session_retirement_reuses_unknown_archive(tmp_path, table, operation):
    journal = EffectJournal.create(tmp_path / "ledger.sqlite3", "self")
    before = observation(3, "before")
    if table == "moves":
        journal.reserve(REF, "native", "forward", step=before)
    else:
        journal.prepare_effect(REF, operation, "target", before)
    for ref, native, receipt in (
        (replace(REF, self_id="foreign"), "native", clean()),
        (replace(REF, session_id="foreign"), "native", clean()),
        (replace(REF, run_id="foreign"), "native", clean()),
        (replace(REF, request_id="foreign"), "native", clean()),
        (REF, "foreign", clean("foreign")),
        (REF, "native", clean("foreign")),
        (REF, "native", clean(ack=3)),
        (REF, "native", None),
    ):
        with pytest.raises(MoveHold):
            journal.retire_native_shutdown(ref, native, ACTOR, receipt)
        assert not journal.ready()
    assert journal.retire_native_shutdown(REF, "native", ACTOR, clean())
    source, original, outcome, reason, proof = archive(journal)
    assert (source, outcome, reason) == (table, "UNKNOWN", "NATIVE_SESSION_RETIRED")
    assert original[0] == REF.request_id and proof["before_seq"] == 3
    assert proof["shutdown"]["ack_seq"] == 20 and proof["shutdown"]["exit_code"] == 0
    reopened = EffectJournal(journal.path, "self")
    assert reopened.ready()
    assert not reopened.retire_native_shutdown(REF, "native", ACTOR, clean())
    with pytest.raises(MoveHold):
        reopened.prepare_effect(REF, "EAT", "bread", before)
    assert reopened.ready()


@pytest.mark.parametrize("change", [
    {"ack_seq": 21}, {"connection_end_seq": 20}, {"stdin_close_requested": False},
    {"stdout_eof": False}, {"exit_code": 1}, {"fallback_attempted": True},
])
def test_incomplete_native_shutdown_receipt_is_not_authority(change):
    with pytest.raises(ValueError):
        replace(clean(), **change)


class UncertainPlace(CreateChild):
    """Only packet timing/result evidence is synthetic; Runtime is real."""

    def __init__(self, journal, shutdown_proof=None):
        self.first_place = None
        self.released = None
        self.shutdown_proof = shutdown_proof
        self.shutdown_receipt = None
        self.dispatches = []
        super().__init__(journal)

    async def send_creation(self, key, *, witness, effect_name):
        self.dispatches.append(key)
        if effect_name != "place_oak_plank" or self.first_place is not None:
            return await super().send_creation(key, witness=witness, effect_name=effect_name)
        self.first_place = key
        self.sent.append(effect_name)
        # No success, no not-applied, no immediate release proof.
        self.seq += 1
        self.inbox.put_nowait(MineflayerEffectResult(
            "native", self.seq, key, effect_name, "rejected", "provider result unknown",
        ))
        # The old candidate disappeared; a later independently observed
        # new site can be selected only after the old writer is retired.
        self.site = None

    async def receive(self):
        msg = await super().receive()
        if (self.released and isinstance(msg, MineflayerObservation)
                and msg.kind != "probe" and msg.kind not in ("spawn", "respawn", "death")):
            msg = replace(msg, snapshot=replace(
                msg.snapshot, effect_release=MineflayerEffectRelease(self.released, msg.snapshot.actor),
            ))
        return msg

    async def shutdown(self):
        code = await super().shutdown()
        if self.shutdown_proof == "clean":
            self.shutdown_receipt = clean(ack=self.seq + 1)
        elif self.shutdown_proof == "foreign":
            self.shutdown_receipt = clean("wrong", ack=self.seq + 1)
        return code


@pytest.mark.parametrize("witness", ["exact", "foreign", "absent"])
def test_live_place_hold_recovers_on_later_exact_perception_without_redispatch(tmp_path, monkeypatch, witness):
    async def scenario():
        root = tmp_path / "self"
        sid = create(root, "test", [])
        journal = EffectJournal.create(root / "world.sqlite3", sid)
        child = UncertainPlace(journal)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT", "PLACE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            end = events(session, "RUN_ENDED")[-1]
            assert end["reason"] == "HOLD" and end["outcome"] == "UNKNOWN"
            assert body.physical_authority_held and not journal.ready()
            assert child.sent == ["craft_oak_planks", "place_oak_plank"]
            assert not body.confirmed_available("PLACE", *body._identity)

            # A healthy new frame and an available site cannot unlock HOLD.
            child.site = PlaceCell("minecraft:overworld", 1, 2, 64, 0)
            child.emit("inventory")
            await session.perception.wait_through(child.seq)
            assert body.physical_authority_held and len(child.sent) == 2

            child.released = child.first_place if witness == "exact" else (
                "foreign:place_oak_plank" if witness == "foreign" else None
            )
            child.emit("inventory")
            await session.perception.wait_through(child.seq)
            if witness != "exact":
                assert body.physical_authority_held and not journal.ready()
                assert len(child.sent) == 2
                return

            # The positive old-writer certificate archives UNKNOWN. Runtime
            # re-observes the new candidate and chooses a genuinely new ref.
            await until(lambda: len(events(session, "RUN_ENDED")) >= 3)
            assert not body.physical_authority_held and journal.ready()
            past = events(session, "RUN_ENDED")
            assert past[1]["reason"] == "HOLD" and past[1]["outcome"] == "UNKNOWN"
            assert past[2]["reason"] == "OBSERVED_PLACEMENT" and past[2]["outcome"] == "SUCCESS"
            assert child.sent == ["craft_oak_planks", "place_oak_plank", "place_oak_plank"]
            assert len(set(child.dispatches)) == 3
            source, original, outcome, reason, proof = archive(journal)
            assert source == "effects" and outcome == "UNKNOWN" and reason == "EFFECT_AUTHORITY_RELEASED"
            assert original[0] + ":place_oak_plank" == child.first_place
            assert proof["effect_release"]["action_id"] == child.first_place
            assert proof["observation_kind"] == "inventory"
        finally:
            stop.set()
            await asyncio.wait_for(worker, 4)

    asyncio.run(scenario())


@pytest.mark.parametrize("shutdown", ["clean", "foreign", "absent"])
def test_live_hold_then_exact_clean_close_is_restart_admission_not_effect_success(tmp_path, monkeypatch, shutdown):
    async def scenario():
        root = tmp_path / "self"
        sid = create(root, "test", [])
        journal = EffectJournal.create(root / "world.sqlite3", sid)
        child = UncertainPlace(journal, shutdown)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT", "PLACE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
        assert body.physical_authority_held and not journal.ready()
        end = events(session, "RUN_ENDED")[-1]
        assert end["reason"] == "HOLD" and end["outcome"] == "UNKNOWN"
        stop.set()
        await asyncio.wait_for(worker, 4)
        positive = shutdown == "clean"
        assert body.restart_safe is positive and journal.ready() is positive
        assert child.sent == ["craft_oak_planks", "place_oak_plank"]
        assert restore(root).self_id == sid
        if positive:
            table, original, outcome, reason, proof = archive(journal)
            assert (table, outcome, reason) == ("effects", "UNKNOWN", "NATIVE_SESSION_RETIRED")
            assert original[0] + ":place_oak_plank" == child.first_place
            assert proof["shutdown"]["session_id"] == "native"
            dev = DevStartup(child.started.config.port, child.started.config.username,
                             frozenset({"CRAFT", "PLACE"}), "off", "off")
            assert dev.body(root)._session is None  # New explicit local start is safe.
            # Exercise the actual paired-save preparation gate used by the
            # native runner. No old original or synthetic game data is edited.
            import test_v02_minecraft_save_resume as fixture
            from tools.v02_prepare_minecraft_resume import prepare
            monkeypatch.setattr(fixture, "BOT", child.started.config.username)
            paper = tmp_path / "paper"
            fixture.paper_fixture(paper)
            before = fixture.digest_tree(root), fixture.digest_tree(paper)
            copied = tmp_path / "resume"
            report = prepare(root, paper, copied, username=child.started.config.username,
                             generation=restore(root).generation)
            assert report["physical_ledger_ready"] and report["self_id"] == sid
            assert restore(copied / "self").generation == restore(root).generation
            assert EffectJournal(copied / "self/world.sqlite3", sid).ready()
            assert fixture.digest_tree(copied / "self")["world.sqlite3"] == before[0]["world.sqlite3"]
            assert (fixture.digest_tree(root), fixture.digest_tree(paper)) == before
        else:
            with sqlite3.connect(journal.path) as db:
                assert db.execute("SELECT count(*) FROM effects WHERE state='PREPARED_UNRESOLVED'").fetchone() == (1,)
    asyncio.run(scenario())
