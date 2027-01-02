"""Direct input keeps exact wire, WAL, STOP and actor release without pose settlement."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    OBSERVED_STEPS,
    MineflayerActor,
    MineflayerAdapterProtocolError,
    MineflayerControlRelease,
    MineflayerEffectResult,
    MineflayerRetiredBody,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_move import MoveHold, issue_move_dev
from adapters.mineflayer.v02_native import NativeChannel
from relay_v02.plugins import Ref
from relay_v02.walk import ReflexInput
from test_v02_b2_adjacent import incoming
from test_v02_b2_move import rows
from test_v02_retirement_ledger import archive, observation

REF = Ref("self", "runtime", "run", "move")
ACTOR = MineflayerActor(10, 1)
MARKER = dict(source_seq=3, control="right", dx=1., dz=0.)


def raw_before(**patch):
    row = incoming(3, kind="probe", site=None)
    row["request_id"] = "move:before"
    row["snapshot"].update(reflex_input=MARKER, **patch)
    return row


def decode(row):
    return parse_mineflayer_line(json.dumps(row), move=OBSERVED_STEPS)


def test_direct_wire_only_matching_probe_and_no_ordinary_grant():
    row = decode(raw_before())
    assert row.snapshot.reflex_input == ReflexInput(**MARKER)
    assert row.snapshot.footing is None
    for changes in (
        dict(source_seq=2), dict(source_seq=True), dict(control="jump"),
        dict(dx=0., dz=0.), dict(dz=True), dict(extra="invalid"),
    ):
        item=raw_before()
        item["snapshot"]["reflex_input"] = dict(MARKER, **changes)
        with pytest.raises(MineflayerAdapterProtocolError):
            decode(item)
    for item in (
        dict(raw_before(), request_id="move:after:0"),
        raw_before(footing=dict(source_seq=2, dx=0, dz=1, issued=False)),
        raw_before(reflex_input_refusal="KNOWN_HAZARD"),
    ):
        with pytest.raises(MineflayerAdapterProtocolError):
            decode(item)
    with pytest.raises(MoveHold):
        NativeChannel._validate_probe_destination(row, None)
    NativeChannel._validate_probe_destination(row, None, (1., 0.))
    refuse = raw_before(reflex_input_refusal="KNOWN_HAZARD")
    del refuse["snapshot"]["reflex_input"]
    assert decode(refuse).snapshot.reflex_input_refusal == "KNOWN_HAZARD"
    refuse["snapshot"]["reflex_input_refusal"] = ["KNOWN_HAZARD"]
    with pytest.raises(MineflayerAdapterProtocolError):
        decode(refuse)


class Transport:
    def __init__(self, journal, mode):
        self.journal, self.mode, self.events = journal, mode, []

    async def probe(self, key):
        self.events.append(key)
        if key == "move:before":
            row=raw_before(time=None)
            row["snapshot"]["position"]["y"]=64.7
            return decode(row)
        assert key == "move:after:0"
        row=incoming(6,kind="probe",site=None)
        row["request_id"]=key
        row["snapshot"]["time"]=None
        row["snapshot"]["position"]["y"]=64.2
        if self.mode != "missing":
            row["snapshot"]["control_release"] = dict(action_id="move:stop", actor=dict(entity_id=10, spawn_seq=1))
        return decode(row)

    async def pulse(self, key, control, milliseconds):
        assert (key,control,milliseconds)==("move:start","right",200)
        self.events.append(key)
        [(_,state,stored)] = rows(self.journal.path)
        assert state=="PREPARED_UNRESOLVED" and json.loads(stored)["reflex_input"]==MARKER
        return MineflayerEffectResult("native",4,key,"set_control",
                                    "rejected" if self.mode=="uncertain" else "applied",
                                    "move_start_REFLEX_INPUT_UNKNOWN" if self.mode=="uncertain" else None)

    async def stop(self, key):
        self.events.append(key)
        return MineflayerEffectResult("native",5,key,"clear_controls","applied",None)

    def release_current(self, row):
        return self.mode != "stale" and row.snapshot.control_release == MineflayerControlRelease("move:stop",ACTOR)


@pytest.mark.parametrize("mode", ["applied","uncertain","missing","stale"])
def test_reflex_release_is_not_quiet_pose_or_stop_ack_only(tmp_path, mode):
    journal=EffectJournal.create(tmp_path/"j.sqlite3","self")
    transport=Transport(journal,mode)
    async def run():
        return await issue_move_dev(transport,journal,REF,runtime_session="runtime",native_session="native",control="right")
    if mode in {"missing","stale"}:
        with pytest.raises(MoveHold):
            asyncio.run(run())
        assert not journal.ready() and rows(journal.path)[0][1]=="PREPARED_UNRESOLVED"
    else:
        proof=asyncio.run(run())
        assert journal.ready() and len(proof.after)==1
        if mode=="applied":
            _,state,raw=rows(journal.path)[0]
            record=json.loads(raw)
            assert state=="NATIVE_MOVE_SETTLED"
            assert record["reflex_input_released"] is True and record["before"]["tick"] is None
            assert record["control_release"]["actor"]==dict(entity_id=10,spawn_seq=1)
            assert "quiet_start_seq" not in record
        else:
            assert proof.released_without_pose and archive(journal)[2:4]==("UNKNOWN","CONTROL_RELEASED")
    assert transport.events==["move:before","move:start","move:stop","move:after:0"]


def test_direct_old_body_retirement_uses_actual_original_actor(tmp_path):
    j=EffectJournal.create(tmp_path/"j.sqlite3","self")
    before=decode(raw_before())
    j.reserve(REF,"native","right",step=before)
    fresh=observation(7,spawn=True,retired=MineflayerRetiredBody(10,1,6))
    with pytest.raises(MoveHold):
        j.retire_body("runtime","native",replace(ACTOR,entity_id=11),6,fresh,expected_ref=REF)
    assert not j.ready()
    assert j.retire_body("runtime","native",ACTOR,6,fresh,expected_ref=REF)
    assert j.ready() and archive(j)[2:4]==("UNKNOWN","BODY_RETIRED")


@pytest.mark.parametrize("reason", ["KNOWN_HAZARD","OBSTRUCTED","FALL_RISK","MIXED_BLOCKED"])
def test_reflex_typed_refusal_roundtrip_without_input_or_route(reason):
    raw=raw_before(reflex_input_refusal=reason)
    del raw["snapshot"]["reflex_input"]
    row=decode(raw)
    assert row.snapshot.reflex_input_refusal == reason
    assert row.snapshot.reflex_input is None and row.snapshot.footing is None
    NativeChannel._validate_probe_destination(row,None,(1.,0.))
    with pytest.raises(MoveHold):
        NativeChannel._validate_probe_destination(row,None)
