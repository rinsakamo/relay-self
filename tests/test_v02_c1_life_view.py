"""The standard isolated entry wires read-only life facts, not a home or a MOVE grant."""

import asyncio
import json

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerStreamDecoder,
)
from adapters.mineflayer.v02_observe import MineflayerObservationBody
from relay_v02.minecraft_dev import configured_world
from relay_v02.perception import Perception
from test_mineflayer_process_session import ShutdownProcess, observation_line, started_line

CONFIG = dict(world="minecraft_observe", minecraft_observe={
    "isolated_dev": True, "port": 25579, "username": "RelayTrial", "life_view": "v1",
})


def header():
    data = json.loads(started_line())
    data["config"].update(port=25579, username="RelayTrial", version="1.21.8", life_view="v1")
    return json.dumps(data) + "\n"


def observation(seq, *, bed, kind="spawn", actor=1, hp=20, clock=None):
    data = json.loads(observation_line())
    data.update(seq=seq, kind=kind, life_view=dict(bed_reachable=bed))
    data["snapshot"].update(actor=dict(entity_id=4, spawn_seq=actor), health=hp, time=clock)
    return json.dumps(data) + "\n"


def test_configured_read_only_native_observation_cannot_infer_home(tmp_path, monkeypatch):
    config = configured_world(CONFIG, "mock").native()
    assert config.life_view == "v1" and config.argv("bridge")[-2:] == ("--life-view", "v1")
    bridge = tmp_path / "fixture.mjs"
    bridge.touch()
    clock = dict(time_of_day=1, day=0, is_day=True)
    child = ShutdownProcess([x.encode() for x in (
        header(), observation(1, bed=None, clock=clock),  # Cached clock is not a time observation.
        observation(2, bed=True, kind="time", clock=clock),
        observation(3, bed=None, kind="death", hp=0),
        observation(4, bed=None, kind="respawn", hp=0),
        observation(5, bed=None, actor=5, clock=clock),
    )], 6)
    native_args = []

    async def launch(*args, **kwargs):
        native_args.append(args)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    body = MineflayerObservationBody(config, bridge_path=bridge, allow_respawn=True)
    percept = Perception("id", "self-session")

    async def case():
        assert not await body.connect("id", "self-session")
        try:
            assert percept.receive(await body.observe())
            assert percept.get("Daylight").state.value is None
            assert percept.get("BedReachable").state.value is None
            assert percept.receive(await body.observe())
            assert percept.get("Daylight").state.value == 1
            assert percept.get("BedReachable").state.value == 1
            assert percept.get("AtShelter").state.value is None
            assert percept.get("ReturnMargin").state.value is None
            assert not child.stdin.writes
            assert percept.receive(await body.observe())
            assert not percept.body_available
            assert percept.get("BedReachable").state.value is None
            assert percept.receive(await body.observe())
            assert percept.body_available
            assert percept.get("BedReachable").state.value is None
            assert percept.get("Daylight").state.value is None
        finally:
            await body.close()

    asyncio.run(case())
    assert native_args[0][-2:] == ("--life-view", "v1")
    assert [json.loads(msg)["type"] for msg in child.stdin.writes] == ["shutdown"]


def test_life_view_is_strictly_bound_to_header_and_body():
    decoder = MineflayerStreamDecoder()
    decoder.decode(started_line().decode())
    with pytest.raises(MineflayerAdapterProtocolError):
        decoder.decode(observation(1, bed=True))
    decoder = MineflayerStreamDecoder()
    decoder.decode(header())
    row = json.loads(observation(1, bed=True))
    del row["snapshot"]["actor"]
    with pytest.raises(MineflayerAdapterProtocolError, match="unconfirmed bed observation"):
        decoder.decode(json.dumps(row))
    row = json.loads(observation(1, bed=True))
    del row["life_view"]
    with pytest.raises(MineflayerAdapterProtocolError):
        decoder.decode(json.dumps(row))
    with pytest.raises(MineflayerAdapterProtocolError):
        decoder.decode(observation(1, bed=1))
    assert decoder.next_seq == 1
    assert decoder.decode(observation(1, bed=True)).bed_reachable is True
