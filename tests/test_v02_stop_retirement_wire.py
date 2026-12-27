"""Strict new Native STOP/retirement facts, with old streams remaining admissible."""

import json
from copy import deepcopy

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerActor,
    MineflayerAdapterProtocolError,
    MineflayerControlRelease,
    MineflayerRetiredBody,
    MineflayerStreamDecoder,
    parse_mineflayer_line,
)
from test_mineflayer_process_session import observation_line, started_line


def observation(seq=5, kind="probe", actor=(7, 1), request="run:part:0:after:3"):
    row=json.loads(observation_line())
    row.update(seq=seq,kind=kind)
    if actor is not None:
        row["snapshot"]["actor"]=dict(entity_id=actor[0],spawn_seq=actor[1])
    if request is not None:
        row["request_id"]=request
    return row


def release_row():
    row=observation()
    row["snapshot"]["control_release"]=dict(
        action_id="run:part:0:stop",actor=dict(entity_id=7,spawn_seq=1),
    )
    return row


def retired_row():
    row=observation(8,"spawn",(7,8),None)
    row["snapshot"]["retired_body"]=dict(entity_id=7,spawn_seq=1,death_seq=6)
    return row


def parse(row):
    return parse_mineflayer_line(json.dumps(row))


def test_typed_proofs_and_historical_absence():
    row=parse(release_row())
    assert row.snapshot.control_release == MineflayerControlRelease("run:part:0:stop", MineflayerActor(7,1))
    assert row.snapshot.retired_body is None
    row=parse(retired_row())
    assert row.snapshot.retired_body == MineflayerRetiredBody(7,1,6)
    assert row.snapshot.retired_body.actor == MineflayerActor(7,1)
    assert row.snapshot.control_release is None
    old=parse(observation())
    assert old.snapshot.control_release is old.snapshot.retired_body is None


@pytest.mark.parametrize("case", [
    "wrong-event","wrong-prefix","wrong-index","index-overflow","wrong-action","foreign-actor",
    "wrong-generation","future-actor","absent-actor","zero-health","extra-key","null",
    "invalid-actor-int","oversize-actor","both-proofs",
])
def test_reject_malformed_or_mismatched_stop_proof(case):
    row=release_row()
    snap=row["snapshot"]
    proof=snap["control_release"]
    if case=="wrong-event":
        row["kind"]="move"
        row.pop("request_id")
    elif case=="wrong-prefix":
        row["request_id"]="other:part:0:after:3"
    elif case=="wrong-index":
        row["request_id"]="run:part:0:after:03"
    elif case=="index-overflow":
        row["request_id"]="run:part:0:after:128"
    elif case=="wrong-action":
        proof["action_id"]="run:part:0:start"
    elif case=="foreign-actor":
        proof["actor"]["entity_id"]=8
    elif case=="wrong-generation":
        proof["actor"]["spawn_seq"]=2
    elif case=="future-actor":
        proof["actor"]["spawn_seq"]=5
        snap["actor"]["spawn_seq"]=5
    elif case=="absent-actor":
        snap.pop("actor")
    elif case=="zero-health":
        snap["health"]=0
    elif case=="extra-key":
        proof["settled"]=True
    elif case=="null":
        snap["control_release"]=None
    elif case=="invalid-actor-int":
        proof["actor"]["spawn_seq"]=True
    elif case=="oversize-actor":
        proof["actor"]["entity_id"]=2**53
        snap["actor"]["entity_id"]=2**53
    elif case=="both-proofs":
        snap["retired_body"]=dict(entity_id=7,spawn_seq=1,death_seq=2)
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)


@pytest.mark.parametrize("case", [
    "wrong-event","old-generation","foreign-actor","future-death","same-generation",
    "wrong-death-order","boolean","missing-current-actor","null","extra-key","dead-spawn",
])
def test_reject_invalid_retirement_fact(case):
    row=retired_row()
    snap=row["snapshot"]
    proof=snap["retired_body"]
    if case=="wrong-event":
        row["kind"]="respawn"
    elif case=="old-generation":
        snap["actor"]["spawn_seq"]=7
    elif case=="foreign-actor":
        snap["actor"]["entity_id"]=8
    elif case=="future-death":
        proof["death_seq"]=9
    elif case=="same-generation":
        proof["spawn_seq"]=8
    elif case=="wrong-death-order":
        proof["death_seq"]=1
    elif case=="boolean":
        proof["death_seq"]=True
    elif case=="missing-current-actor":
        snap.pop("actor")
    elif case=="null":
        snap["retired_body"]=None
    elif case=="extra-key":
        proof["alive"]=True
    elif case=="dead-spawn":
        snap["health"]=0
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)


def decoder():
    stream=MineflayerStreamDecoder()
    stream.decode(started_line().decode())
    stream.decode(json.dumps(observation(1,"spawn",(7,1),None)))
    return stream


def effect(seq, action="run:part:0:stop", kind="clear_controls", result="applied"):
    return dict(type="effect_result",session_id="session-1",seq=seq,
                action_id=action,effect=kind,result=result,
                error=None if result=="applied" else "rejected")


def test_stream_control_release_needs_actual_prior_matching_stop_ack():
    stream=decoder()
    row=release_row()
    row["seq"]=2
    with pytest.raises(MineflayerAdapterProtocolError,match="matching stream STOP"):
        stream.decode(json.dumps(row))
    stream.decode(json.dumps(effect(2)))
    row["seq"]=3
    assert stream.decode(json.dumps(row)).snapshot.control_release
    row["seq"]=4
    row["request_id"]="run:part:0:after:4"
    assert stream.decode(json.dumps(row)).snapshot.control_release
    stream.decode(json.dumps(effect(5,action="other:start",kind="set_control")))
    row["seq"]=6
    with pytest.raises(MineflayerAdapterProtocolError,match="matching stream STOP"):
        stream.decode(json.dumps(row))


@pytest.mark.parametrize("prior", ["missing","rejected","foreign"])
def test_stream_no_release_from_missing_rejected_or_foreign_stop(prior):
    stream=decoder()
    row=release_row()
    row["seq"]=2
    if prior!="missing":
        stream.decode(json.dumps(effect(2,action="foreign:stop" if prior=="foreign" else "run:part:0:stop",
                                        result="rejected" if prior=="rejected" else "applied")))
        row["seq"]=3
    with pytest.raises(MineflayerAdapterProtocolError,match="matching stream STOP"):
        stream.decode(json.dumps(row))


def test_stream_retirement_needs_actual_prior_same_actor_death_and_is_consumed():
    stream=decoder()
    dead=observation(2,"death",(7,1),None)
    dead["snapshot"]["health"]=0
    stream.decode(json.dumps(dead))
    mark=observation(3,"respawn",None,None)
    stream.decode(json.dumps(mark))
    fresh=retired_row()
    fresh.update(seq=4)
    fresh["snapshot"]["actor"]["spawn_seq"]=4
    fresh["snapshot"]["retired_body"]["death_seq"]=2
    wrong=deepcopy(fresh)
    wrong["snapshot"]["retired_body"]["death_seq"]=3
    with pytest.raises(MineflayerAdapterProtocolError,match="matching stream death"):
        stream.decode(json.dumps(wrong))
    assert stream.decode(json.dumps(fresh)).snapshot.retired_body.death_seq==2
    fresh["seq"]=5
    fresh["snapshot"]["actor"]["spawn_seq"]=5
    with pytest.raises(MineflayerAdapterProtocolError,match="matching stream death"):
        stream.decode(json.dumps(fresh))


def test_old_stream_may_spawn_without_any_retirement_metadata():
    stream=decoder()
    # Historical rows are unchanged even if a reconnect never emitted proof.
    row=observation(2,"spawn",(8,2),None)
    assert stream.decode(json.dumps(row)).snapshot.retired_body is None


def test_stream_changed_unadmitted_actor_cannot_inherit_old_stop():
    stream=decoder()
    stream.decode(json.dumps(effect(2)))
    # A historical observation may lack a fresh spawn marker. It is not
    # authority to carry an old STOP proof into that body generation.
    stream.decode(json.dumps(observation(3,"health",(7,3),None)))
    row=release_row()
    row["seq"]=4
    with pytest.raises(MineflayerAdapterProtocolError,match="matching stream STOP"):
        stream.decode(json.dumps(row))
