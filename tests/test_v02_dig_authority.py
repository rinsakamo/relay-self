"""Runtime/LiveBody DIG effect evidence and authority release are independent."""
import asyncio
import json
import sqlite3
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEffectResult, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_gather import GatherObservation
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import ScriptedChild
from test_v02_gather_runtime import CELL, LEVEL, GatherChild

SECOND = (1, 65, 4)


class AuthorityDigChild(GatherChild):
    def __init__(self, journal, mode):
        super().__init__(journal, mode)
        self.variant = mode
        self.started.config = replace(self.started.config, gather="dig")
        self.read_count = 0
        self.release_reads = 0
        self.next_target = False
        self.ended = False
        self.pending_cell = None

    async def send_dig_block(self, key, *, witness, cell):
        assert witness == self.before
        assert records(self.journal)[-1][2] == "PREPARED_UNRESOLVED"
        self.sent.append(cell)
        assert self.sent == [CELL] or self.sent == [CELL, SECOND]
        self.pending_cell = cell
        self.seq += 1
        if cell == SECOND:
            assert self.variant in {"released", "late"} and self.next_target
            self.inbox.put_nowait(MineflayerEffectResult(
                "native", self.seq, key, "dig_block", "applied", None,
                authority_released=True))
        else:
            self.inbox.put_nowait(MineflayerEffectResult(
                "native", self.seq, key, "dig_block", "applied", None,
                authority_released=None if self.variant == "no-release" else True))

    async def send_observe(self, key):
        self.probes.append(key)
        if key.endswith(":before"):
            self.before = key
        if ":after:" in key and self.pending_cell == CELL:
            self.read_count += 1
            if self.variant == "late" and self.read_count == 5:
                self.next_target = True
        if key.endswith(":authority_release"):
            self.release_reads += 1
            if self.variant == "missing-probe":
                raise TimeoutError("synthetic missing authority probe")
            self.next_target = self.variant == "released"
        self.emit("probe", key)

    async def receive(self):
        row = await ScriptedChild.receive(self)
        if not isinstance(row, MineflayerObservation):
            return row
        req = row.request_id or ""
        release = req.endswith(":authority_release")
        objects_epoch = 2 if release and self.variant == "wrong-scope" else 1
        if self.next_target:
            block = (ObservedBlock(*SECOND, "oak_log"),)
        elif self.ended:
            block = ()
        else:
            block = (ObservedBlock(*CELL, "oak_log"),)
        proof = None
        if ":after:" in req:
            if self.pending_cell == CELL and self.variant == "late" and self.read_count == 5:
                proof = GatherObservation(self.before, LEVEL, 1, CELL, ())
            elif self.pending_cell == SECOND:
                proof = GatherObservation(self.before, LEVEL, 1, SECOND, ())
                self.next_target = False
                self.ended = True
                block = ()
        return replace(row, snapshot=replace(
            row.snapshot, inventory=(), gather=proof, nearby_entities=(),
            nearby_entities_coverage=replace(row.snapshot.nearby_entities_coverage,candidate_count=0),
            hand_ready=not (release and self.variant == "wrong-hand"),
            observed_objects=ObservedObjects(LEVEL, objects_epoch, block, ()) if block else None))


@pytest.mark.parametrize("mode", ("released", "late", "no-release", "missing-probe", "wrong-hand", "wrong-scope"))
def test_dig_runtime_authority_and_late_independent_proof(tmp_path, monkeypatch, mode):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root/"world.sqlite3",create(root,"必要な材料を集める。",[]))
        child = AuthorityDigChild(journal,mode)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
        body = LiveBody(child.started.config,journal=journal,operations=frozenset({"DIG"}))
        stop,worker,s=await started(root,MockBackend(),body)
        try:
            await until(lambda: bool(events(s,"RUN_ENDED")))
            end=events(s,"RUN_ENDED")[0]
            assert end["skill_id"]=="DIG"
            assert child.read_count==5
            if mode in {"released","late"}:
                assert (end["outcome"],end["reason"])==(
                    ("UNKNOWN","EFFECT_AUTHORITY_RELEASED") if mode=="released"
                    else ("SUCCESS","OBSERVED_BLOCK_REMOVAL"))
                await until(lambda:len(events(s,"RUN_ENDED"))>=2)
                later=events(s,"RUN_ENDED")[1]
                assert later["reason"]=="OBSERVED_BLOCK_REMOVAL"
                assert later["skill_id"]=="DIG"
                assert child.release_reads==(1 if mode=="released" else 0)
                assert child.sent==[CELL,SECOND]
                assert journal.ready() and not body._hold
                with sqlite3.connect(journal.path) as db:
                    retired = (db.execute("SELECT outcome,reason,proof_json FROM retired_operations").fetchall()
                               if db.execute("SELECT 1 FROM sqlite_master WHERE name='retired_operations'").fetchone() else [])
                    if mode=="released":
                        assert len(retired)==1 and retired[0][:2]==("UNKNOWN","EFFECT_AUTHORITY_RELEASED")
                        assert json.loads(retired[0][2])["ack"]["authority_released"] is True
                    else:
                        assert not retired
                    assert db.execute("SELECT COUNT(*) FROM effects WHERE state='OBSERVED'").fetchone()==((1,) if mode=="released" else (2,))
            else:
                await asyncio.sleep(.05)
                assert end["outcome"]=="UNKNOWN" and end["reason"]=="HOLD"
                assert child.sent==[CELL]
                assert not journal.ready() and body._hold
                assert records(journal)[0][2]=="PREPARED_UNRESOLVED"
                assert child.release_reads==(0 if mode=="no-release" else 1)
                with sqlite3.connect(journal.path) as db:
                    assert (not db.execute("SELECT 1 FROM sqlite_master WHERE name='retired_operations'").fetchone()
                            or db.execute("SELECT COUNT(*) FROM retired_operations").fetchone()==(0,))
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(run())


@pytest.mark.parametrize("reason", ("dig_target_changed", "dig_scope_changed"))
@pytest.mark.parametrize("proven", (True, False))
def test_realistic_rejected_dig_terminal_releases_only_when_exactly_certified(tmp_path, monkeypatch, reason, proven):
    from adapters.mineflayer.python_protocol import parse_mineflayer_line

    async def case():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Gather", []))

        class Child(AuthorityDigChild):
            async def send_dig_block(self, key, *, witness, cell):
                if cell == SECOND:
                    return await super().send_dig_block(key, witness=witness, cell=cell)
                assert witness == self.before and cell == CELL
                assert records(self.journal)[-1][2] == "PREPARED_UNRESOLVED"
                self.sent.append(cell)
                self.pending_cell = cell
                self.seq += 1
                raw = dict(type="effect_result", session_id="native", seq=self.seq,
                           action_id=key, effect="dig_block", result="rejected", error=reason)
                if proven:
                    raw["authority_released"] = True
                self.inbox.put_nowait(parse_mineflayer_line(json.dumps(raw), gather="dig"))

        child = Child(journal, "released" if proven else "no-release")

        async def launch(*_args, **_kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"DIG"}))
        stop, worker, s = await started(root, MockBackend(), body)
        try:
            await until(lambda: len(events(s, "RUN_ENDED")) >= (2 if proven else 1))
            rows = events(s, "RUN_ENDED")
            assert (rows[0]["outcome"], rows[0]["reason"]) == (
                "UNKNOWN", "EFFECT_AUTHORITY_RELEASED" if proven else "HOLD")
            assert child.read_count == 0  # A rejection is not a successful effect.
            assert journal.ready() is proven and body._hold is not proven
            assert child.sent == ([CELL, SECOND] if proven else [CELL])
            if proven:
                assert rows[1]["reason"] == "OBSERVED_BLOCK_REMOVAL"
                with sqlite3.connect(journal.path) as db:
                    archived = db.execute("SELECT proof_json FROM retired_operations").fetchone()
                    assert json.loads(archived[0])["ack"]["authority_released"] is True
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())
