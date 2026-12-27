"""Durable UNKNOWN retirement; no physical action success is manufactured."""
import json
import sqlite3
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerActor,
    MineflayerControlRelease,
    MineflayerEffectResult,
    MineflayerRetiredBody,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_move import MoveHold
from relay_v02.plugins import Ref
from test_v02_b2_adjacent import incoming

REF = Ref("self", "runtime", "run", "move")
ACTOR = MineflayerActor(10,1)


def observation(seq, suffix=None, *, spawn=False, release=None, retired=None):
    body = incoming(seq, kind="spawn" if spawn else "probe", site=None if spawn else
                    dict(source_seq=2,dx=0,dz=1,issued=False))
    if suffix is not None:
        body["request_id"] = REF.request_id + ":" + suffix
    if spawn:
        body["snapshot"]["actor"]["spawn_seq"] = seq
    row = parse_mineflayer_line(json.dumps(body), move="adjacent_once")
    return replace(row,snapshot=replace(row.snapshot, control_release=release, retired_body=retired))


def archive(journal):
    with sqlite3.connect(journal.path) as db:
        row = db.execute("SELECT table_name,original_json,outcome,reason,proof_json FROM retired_operations").fetchone()
        return row[0],json.loads(row[1]),row[2],row[3],json.loads(row[4])


def ack(suffix,effect,seq):
    return MineflayerEffectResult("native",seq,REF.request_id+":"+suffix,effect,"applied",None)


def test_control_release_unknown_is_durable_and_cannot_reissue(tmp_path):
    journal = EffectJournal.create(tmp_path/"ledger.sqlite3", "self")
    before = observation(3,"before")
    journal.reserve(REF,"native","forward",step=before)
    start, stop = ack("start","set_control",4), ack("stop","clear_controls",5)
    valid = observation(6,"after:0",release=MineflayerControlRelease("move:stop",ACTOR))
    wrong = replace(valid,request_id="other:after:0",snapshot=replace(
        valid.snapshot,control_release=MineflayerControlRelease("other:stop",ACTOR)))
    for bad in (observation(6,"after:0"), wrong):
        with pytest.raises(MoveHold):
            journal.retire_move_after_stop(REF,"native","forward",before,start,stop,bad)
        assert not journal.ready()
    assert journal.retire_move_after_stop(REF,"native","forward",before,start,stop,
                                          observation(6,"after:0",release=MineflayerControlRelease("move:stop",ACTOR)))
    table, old, outcome, reason, proof = archive(journal)
    assert (table,outcome,reason) == ("moves","UNKNOWN","CONTROL_RELEASED")
    assert old[0] == REF.request_id and old[5] == "PREPARED_UNRESOLVED" and proof["before"] == 3
    reopened = EffectJournal(journal.path,"self")
    assert reopened.ready() and not reopened.confirmed_move(REF,"native","forward")
    with pytest.raises(MoveHold):
        reopened.reserve(REF,"native","forward",step=before)
    with pytest.raises(MoveHold):
        reopened.prepare_effect(REF,"EAT","bread",before)
    assert reopened.ready()


@pytest.mark.parametrize("table", ["moves","effects"])
def test_replacement_actor_retires_only_its_old_unknown(tmp_path,table):
    journal = EffectJournal.create(tmp_path/"ledger.sqlite3","self")
    before = observation(3,"before")
    if table == "moves":
        journal.reserve(REF,"native","forward",step=before)
    else:
        journal.prepare_effect(REF,"EAT","bread",before)
    spawn = observation(7,spawn=True,retired=MineflayerRetiredBody(10,1,6))
    for runtime,native,death in (("other","native",6),("runtime","other",6),("runtime","native",5)):
        with pytest.raises(MoveHold):
            journal.retire_body(runtime,native,ACTOR,death,spawn)
        assert not journal.ready()
    with pytest.raises(MoveHold):
        journal.retire_body("runtime","native",ACTOR,6,spawn,
                            expected_ref=Ref("self","runtime","different","move"))
    assert journal.retire_body("runtime","native",ACTOR,6,spawn,expected_ref=REF)
    source, original,outcome,reason,evidence = archive(journal)
    assert (source,outcome,reason) == (table,"UNKNOWN","BODY_RETIRED")
    assert original[0] == REF.request_id and evidence["retired_body"]["death_seq"] == 6
    assert journal.ready() and not journal.retire_body("runtime","native",ACTOR,6,spawn)
    other = Ref("self","runtime","next","new")
    next_before = replace(before,request_id="new:before")
    journal.prepare_effect(other,"EAT","bread",next_before)
    assert not journal.ready()
