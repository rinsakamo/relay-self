"""Wheat through ordinary SELECT and the existing Runtime and real SQLite owner."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer import v02_effects
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerObservation,
    MineflayerStreamDecoder,
    encode_agro,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.agro import (
    AGRO_EFFECTS,
    AGRO_OPERATIONS,
    AGRO_REASONS,
    LEGACY_AGRO_OPERATIONS,
    AgroProof,
    AgroView,
)
from relay_v02.decision import Capability, Skill, repeat_blocked
from relay_v02.minecraft_dev import configured_world
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_mineflayer_process_session import observation_line, started_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild

LEVEL = "minecraft:overworld"
CELL = (0, 64, -1)
TARGET = f"{LEVEL}@1:{CELL[0]}:{CELL[1]}:{CELL[2]}"


def view(operation, *, seeds=3, wheat=0, epoch=1, readback=None, has_crop=True):
    return dict(
        level=LEVEL, epoch=epoch, seeds=seeds, wheat=wheat,
        sow=CELL if operation == "SOW" and has_crop else None,
        harvest=CELL if operation == "HARVEST" and has_crop else None,
        readback=readback,
    )


class CropChild(ScriptedChild):
    def __init__(self, journal, operation, mode):
        super().__init__(journal)
        self.operation, self.result_mode = operation, mode
        self.started.config = replace(CONFIG, agro=True)
        self.witness = self.crop_seq = None
        self.seeds = 3 if operation == "SOW" else 0
        self.wheat = 2 if mode == "stocked" else 0
        self.has_crop = mode != "crop-later"

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        proof = None
        epoch = 1
        if self.witness and (row.request_id or "").startswith(self.witness[:-7] + ":after:"):
            if self.result_mode != "ack-only":
                proof = dict(witness=self.witness, effect=AGRO_EFFECTS[self.operation], cell=CELL)
            epoch = 2 if self.result_mode == "scope" else 1
        frame = json.loads(observation_line())
        kind = "crop" if row.seq == self.crop_seq else row.kind
        frame.update(session_id=row.session_id, seq=row.seq, kind=kind)
        if row.request_id is not None:
            frame["request_id"] = row.request_id
        inventory = [dict(name=name, count=n, slot=slot) for name, n, slot in (
            ("wheat_seeds", self.seeds, 36), ("wheat", self.wheat, 9),
        ) if n]
        frame["snapshot"].update(
            position=dict(x=row.snapshot.position.x, y=64, z=0),
            actor=dict(entity_id=10, spawn_seq=self.spawn_seq),
            readiness=dict(hand=True, nearby=True), inventory=inventory,
            agro=view(self.operation, seeds=self.seeds, wheat=self.wheat,
                      epoch=epoch, readback=proof, has_crop=self.has_crop),
        )
        return parse_mineflayer_line(json.dumps(frame), agro=True)

    async def send_observe(self, key):
        self.probes.append(key)
        self.emit("probe", key)

    async def send_agro(self, key, *, witness, cancel=False):
        effect = AGRO_EFFECTS[self.operation]
        assert key == witness[:-7] + ":" + effect and witness == self.probes[-1]
        assert records(self.journal)[0] == (self.operation, TARGET, "PREPARED_UNRESOLVED", None)
        self.sent.append("cancel_agro" if cancel else effect)
        if cancel or self.result_mode == "pending":
            return
        self.witness = witness
        self.has_crop = False
        if self.operation == "SOW" and self.result_mode != "no-spend":
            self.seeds -= 1
        self.ack(key, effect)


class Defer(MockBackend):
    def __init__(self):
        self.calls = 0

    async def select(self, prompt, identifiers):
        self.calls += 1
        options = json.loads(prompt)["options"]
        assert any(isinstance(o, dict) and o["skill"]["operation"] == "SOW" for o in options.values())
        return next(key for key, op in options.items() if op == "DEFER")


@pytest.mark.parametrize("operation, mode", [
    ("SOW", "ok"), ("HARVEST", "ok"), ("HARVEST", "crop-later"),
    ("SOW", "no-spend"), ("HARVEST", "ack-only"), ("HARVEST", "scope"),
    ("HARVEST", "stocked"), ("SOW", "defer"), ("SOW", "pending"),
    ("HARVEST", "forced-between"),
])
def test_c_wheat_uses_real_goal_selection_and_existing_journal(tmp_path, monkeypatch, operation, mode):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
    child = CropChild(journal, operation, mode)
    body = LiveBody(child.started.config, journal=journal, operations=AGRO_OPERATIONS)
    original_io = v02_effects.joined_io
    backend = Defer() if mode == "defer" else MockBackend()

    async def launch(*_args, **_kwargs):
        return child

    async def force_after_reserve(function, *args):
        result = await original_io(function, *args)
        if function == journal.prepare_effect:
            child.emit("forcedMove")
            child.emit("move")  # Same position must not re-arm the reservation.
            await until(lambda: body.channel.latest.seq == child.seq)
        return result

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    if mode == "forced-between":
        monkeypatch.setattr(v02_effects, "joined_io", force_after_reserve)

    async def case():
        stop, worker, session = await started(root, backend, body)
        try:
            if mode == "crop-later":
                assert not child.sent and not records(journal)
                child.has_crop = True
                child.emit("move")
                child.crop_seq = child.seq
            if mode == "defer":
                if mode == "defer":
                    await until(lambda: backend.calls == 1 and session.execution.cognition.latest)
                for _ in range(6):
                    child.emit("move")
                await until(lambda: session.perception.sequence == child.seq)
                assert not child.sent and not records(journal)
                if mode == "defer":
                    assert backend.calls == 1
                else:
                    assert not tuple(session.execution.capability.candidates())
                return
            if mode == "pending":
                await until(lambda: child.sent == [AGRO_EFFECTS[operation]])
                run, = tuple(session.execution.runs)
                assert session.execution.cancel(run)
                await until(lambda: len(child.sent) == 2)
                await until(lambda: bool(events(session, "RUN_ENDED")))
                assert child.sent[-1] == "cancel_agro" and len(child.probes) == 2
                assert child.probes[-1].endswith(":effect_release:" + AGRO_EFFECTS[operation])
                assert not journal.ready() and body._hold
                return
            await until(lambda: bool(events(session, "RUN_ENDED")))
            result, = events(session, "RUN_ENDED")
            if mode == "forced-between":
                assert (result["outcome"], result["reason"]) == (None, "STALE_TARGET")
                assert not child.sent and not records(journal) and journal.ready() and not body._hold
                return
            ((kind, target, state, evidence),) = records(journal)
            assert (kind, target) == (operation, TARGET)
            writes = [] if mode == "forced-between" else [AGRO_EFFECTS[operation]]
            assert child.sent == writes and len(child.readers) == 1
            if mode in ("ok", "crop-later", "stocked"):
                assert state == "OBSERVED" and journal.ready()
                assert result["reason"] == AGRO_REASONS[operation] and result["outcome"] == "SUCCESS"
                facts = json.loads(evidence)["facts"]
                assert facts["site"] == TARGET and "inventory_gain" not in facts
                if operation == "SOW":
                    assert facts["seed_count"] == [3, 2]
                else:
                    assert result["native_evidence"]["observed_types"] == [["crop", "wheat"]]
            else:
                assert result["reason"] == "HOLD" and result["outcome"] == "UNKNOWN"
                assert state == "PREPARED_UNRESOLVED" and not journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_only_negotiated_wheat_can_reach_the_game_protocol():
    row = json.loads(started_line())
    row["config"].update(port=25579, version="1.21.8", agro=True)
    stream = MineflayerStreamDecoder()
    assert stream.decode(json.dumps(row)).config.agro
    frame = json.loads(observation_line())
    frame["snapshot"].update(
        position=dict(x=0, y=64, z=0), readiness=dict(hand=True, nearby=True),
        actor=dict(entity_id=10, spawn_seq=1), inventory=[],
        agro=view("HARVEST", seeds=0),
    )
    assert stream.decode(json.dumps(frame)).snapshot.agro.harvest == CELL
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(frame))
    frame["snapshot"]["agro"]["harvest"] = (0, 64, 3)
    with pytest.raises(MineflayerAdapterProtocolError, match="current body"):
        parse_mineflayer_line(json.dumps(frame), agro=True)
    frame["snapshot"]["agro"] = view("HARVEST", seeds=0, readback=dict(
        witness="r:before", effect="harvest_wheat", cell=CELL,
    ))
    frame.update(kind="probe", request_id="r:after:5")
    with pytest.raises(MineflayerAdapterProtocolError, match="body probe"):
        parse_mineflayer_line(json.dumps(frame), agro=True)
    with pytest.raises(MineflayerAdapterProtocolError, match="binding"):
        encode_agro("other:harvest_wheat", witness="r:before")
    assert json.loads(encode_agro("r:sow_wheat", witness="r:before"))["effect"] == "sow_wheat"
    assert json.loads(encode_agro("r:sow_wheat", witness="r:before", cancel=True))["type"] == "cancel_agro"

    settings = {"world": "minecraft_dev", "minecraft_dev": dict(
        isolated_dev=True, port=25579, username="RelayTrial", operations=["SOW", "HARVEST"], chat="off",
    ), "llama_cpp": dict(profile="known", budget={})}
    assert configured_world(settings, "llama_cpp").operations == LEGACY_AGRO_OPERATIONS
    settings["minecraft_dev"]["operations"] = sorted(AGRO_OPERATIONS)
    assert configured_world(settings, "llama_cpp").operations == AGRO_OPERATIONS
    settings["minecraft_dev"]["operations"] = ["HARVEST"]
    with pytest.raises(ValueError):
        configured_world(settings, "llama_cpp")



@pytest.mark.parametrize(("operation", "opposite"), [("SOW", "HARVEST"), ("HARVEST", "SOW")])
def test_stale_crop_selection_reopens_after_same_plot_switches_operation(operation, opposite):
    p = Perception("self", "session")
    cap = Capability(p, None)
    cap.operations = AGRO_OPERATIONS

    def observe(seq, kind):
        assert p.receive(Frame(
            p.self_id, p.session_id, seq, seq,
            (State("BodyHealth", 20), State("HandReady", 1), State("NearbyReady", 1)),
            agro=AgroView(LEVEL, 1, 3, 0, CELL if kind == "SOW" else None,
                          CELL if kind == "HARVEST" else None),
        ))
        return cap.current()

    before = observe(1, operation)
    after = observe(2, opposite)
    current = observe(3, operation)
    selected = Skill(operation, operation, "AgroPlot", TARGET)
    stale = dict(outcome=None, reason="STALE_BINDING", before=before, after=after,
                 before_sequence=1, after_sequence=2)
    assert not repeat_blocked(stale, selected, current)
    assert repeat_blocked({**stale, "after": current}, selected, current)

class MultiCropChild(CropChild):
    def __init__(self, journal):
        super().__init__(journal, "HARVEST", "stocked")
        self.carrot_seen = True

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        wheat = row.snapshot.agro
        proof = AgroProof(self.witness, AGRO_EFFECTS["HARVEST"], (1,64,0), crop="carrot") if self.witness and (
            row.request_id or "").startswith(self.witness[:-7]+":after:") else None
        carrot = AgroView(LEVEL, 1, 0, 0, None, (1,64,0) if self.carrot_seen else None,
                          proof, crop="carrot")
        agro = replace(carrot, alternatives=(replace(wheat, readback=None, harvest=CELL),)) if proof else replace(
            wheat, alternatives=(carrot,))
        return replace(row, snapshot=replace(row.snapshot, agro=agro))

    async def send_agro(self, key, *, witness, cancel=False, target=None):
        assert target == LEVEL + "@1:1:64:0#carrot" and not cancel
        self.sent.append((AGRO_EFFECTS["HARVEST"],target))
        self.witness = witness
        self.carrot_seen = False
        self.ack(key, AGRO_EFFECTS["HARVEST"])


class ChooseCarrot(MockBackend):
    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        choices = {key: row for key,row in options.items() if isinstance(row,dict)}
        carrot=next((key for key,row in choices.items() if row["skill"]["target"].endswith("#carrot")),None)
        if carrot and not getattr(self,"chosen",False):
            assert any(row["skill"]["target"] == TARGET for row in choices.values())
            self.chosen=True
            return carrot
        return identifiers[-1]


def test_runtime_selects_independent_crop_without_native_stock_preference(tmp_path,monkeypatch):
    root=tmp_path/"self"
    journal=EffectJournal.create(root/"world.sqlite3",create(root,"Farm",[]))
    child=MultiCropChild(journal)
    async def launch(*args,**kwargs):
        return child
    monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
    async def scenario():
        body=LiveBody(child.started.config,journal=journal,operations=AGRO_OPERATIONS)
        stop,worker,session=await started(root,ChooseCarrot(),body)
        try:
            await until(lambda: bool(events(session,"RUN_ENDED")))
            result=events(session,"RUN_ENDED")[0]
            assert result["outcome"]=="SUCCESS"
            assert result["target"].endswith("#carrot") and journal.ready()
            assert result["native_evidence"]["observed_types"] == [["crop", "carrot"]]
            assert child.sent==[(AGRO_EFFECTS["HARVEST"], result["target"])]
        finally:
            stop.set()
            await asyncio.wait_for(worker,2)
    asyncio.run(scenario())



def test_agro_premise_tracks_selected_target_not_first_candidate():
    from relay_v02.decision import premise
    carrot=LEVEL+"@1:1:64:0#carrot"
    for offers in ([TARGET,carrot], [carrot,TARGET], carrot):
        assert premise("HARVEST", {"agro_targets":{"HARVEST":offers}}, carrot)==(True,)
    assert premise("HARVEST", {"agro_targets":{"HARVEST":TARGET}}, carrot)==(False,)
