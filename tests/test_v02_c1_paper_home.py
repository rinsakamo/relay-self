"""CPU-only playback on the actual configured receive-only WorldBody and Perception."""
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
from test_mineflayer_process_session import ShutdownProcess
from test_v02_c1_life_view import CONFIG, header, observation

MODE = "paper_home_v1"


def home_header():
    line = json.loads(header())
    line["config"]["life_view"] = MODE
    return json.dumps(line) + "\n"


def home_row(seq, *, home=None, kind="shelter", actor=1, hp=20, bed=None):
    line = json.loads(observation(seq, bed=bed, kind=kind, actor=actor, hp=hp))
    line["life_view"]["home_present"] = home
    line["snapshot"]["readiness"] = dict(hand=True, nearby=True)
    return json.dumps(line) + "\n"


def test_pinned_home_config_and_readback_do_not_grant_a_move(tmp_path, monkeypatch):
    data = CONFIG | {"minecraft_observe": CONFIG["minecraft_observe"] | {"life_view": MODE}}
    config = configured_world(data, "mock").native()
    assert config.argv("bridge")[-2:] == ("--life-view", MODE)
    bridge = tmp_path / "fixture.mjs"
    bridge.touch()
    rows = [
        home_row(1, kind="spawn"), home_row(2, bed=True, kind="move"),
        home_row(3, home=True), home_row(4, kind="move"), home_row(5, home=True),
        home_row(6, kind="death", hp=0), home_row(7, kind="respawn", hp=0),
        home_row(8, kind="spawn", actor=8), home_row(9, actor=8),
    ]
    child = ShutdownProcess([line.encode() for line in [home_header(), *rows]], 10)

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    body = MineflayerObservationBody(config, bridge_path=bridge, allow_respawn=True)
    percept = Perception("id", "self-session")

    async def case():
        assert await body.connect("id", "self-session") == frozenset()
        try:
            for expected in (None, None, 1, None, 1, None, None, None):
                assert percept.receive(await body.observe())
                assert percept.get("AtShelter").state.value == expected
                assert percept.get("ReturnMargin").state.value is None
            assert not child.stdin.writes
        finally:
            await body.close()

    asyncio.run(case())
    assert [json.loads(msg)["type"] for msg in child.stdin.writes] == ["shutdown"]


def test_shelter_positive_is_restricted_to_exact_mode_and_live_source_row():
    decoder = MineflayerStreamDecoder()
    decoder.decode(header())
    with pytest.raises(MineflayerAdapterProtocolError, match="shelter"):
        decoder.decode(observation(1, bed=None, kind="shelter"))
    decoder = MineflayerStreamDecoder()
    decoder.decode(home_header())
    for line in (
        home_row(1, home=1),
        home_row(1, home=False),
        home_row(1, home=True, kind="spawn"),
        home_row(1, home=True, kind="forcedMove"),
        home_row(1, home=True, hp=0),
        observation(1, bed=None, kind="shelter"),
    ):
        with pytest.raises(MineflayerAdapterProtocolError):
            decoder.decode(line)
    assert decoder.next_seq == 1
    assert decoder.decode(home_row(1, home=True)).home_present is True
