"""Directional :before requests through the LiveBody entrypoint and exact WAL."""
import asyncio
import json
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    OBSERVED_STEPS,
    MineflayerAdapterProtocolError,
    MineflayerControlRelease,
    MineflayerWaterState,
    encode_observe,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import ReflexMoveReceipt
from relay_v02.storage import create
from relay_v02.walk import ReflexInput
from test_v02_b1_stop import started
from test_v02_b2_move import rows
from test_v02_c_walk_native import CONFIGURED, DIAGONAL
from test_v02_reflex_evasion import HazardChild, PendingChoice


def test_wire_requires_observed_steps_before_and_unit_direction():
    request = dict(request_id="evade:before", retreat_direction=(1., 0.), move=OBSERVED_STEPS)
    assert json.loads(encode_observe(**request)) == {
        "type": "observe", "request_id": "evade:before", "retreat_direction": [1., 0.],
    }
    for changes in (dict(move="off"), dict(request_id="evade:next"),
                    dict(retreat_direction=(1., 1.)), dict(retreat_direction=(True, 0)),
                    dict(retreat_direction=(float("inf"), 0.)), dict(settled_step=1)):
        with pytest.raises(MineflayerAdapterProtocolError):
            encode_observe(**dict(request, **changes))


class DirectedReadChild(HazardChild):
    def __init__(self, journal, case):
        self.direct_case = case
        self.read_direction = None
        self.fresh_source = None
        self.stop_action = None
        super().__init__(journal, "progress")

    def direct_frame(self, key, *, marker=None, refusal=None, release=False):
        publish = self.inbox.put_nowait

        def patch(row):
            snap = row.snapshot
            pos = snap.position
            if self.direct_case in {"airborne", "water"}:
                pos = replace(pos, y=64.55 if marker is not None else 64.27)
            body = dict(reflex_input=marker, reflex_input_refusal=refusal,
                        footing=None, walk_intents=(), walk_qualification=None,
                        position=pos)
            if self.direct_case == "water":
                body["water_state"] = MineflayerWaterState(False, True, False, None)
            if release:
                body["control_release"] = MineflayerControlRelease(self.stop_action, snap.actor)
            publish(replace(row, snapshot=replace(snap, **body)))

        self.inbox.put_nowait = patch
        try:
            self.emit("probe", key)
        finally:
            self.inbox.put_nowait = publish

    async def send_observe(self, key, *, settled_step=None, retreat_direction=None):
        if retreat_direction is not None:
            assert key.endswith(":before") and self.read_direction is None
            self.read_direction = retreat_direction
            self.fresh_source = self.seq + 1
            self.site = None
            self.probes.append(key)
            marker = (None if self.direct_case in ("missing", "qualified-missing")
                      else ReflexInput(self.fresh_source, "right",
                                       -1. if self.direct_case == "opposite" else 1., 0.))
            self.direct_frame(key, marker=marker, refusal=(
                "KNOWN_HAZARD" if self.direct_case == "qualified-missing" else None))
            return
        if ":after:" in key:
            assert key.endswith(":after:0") and settled_step is None
            self.probes.append(key)
            self.tick += 20
            self.coords = (self.coords[0] + .64, self.coords[1])
            self.direct_frame(key, release=True)
            return
        await super().send_observe(key, settled_step=settled_step)

    async def send_set_control(self, key, **fields):
        assert self.direct_case in ("alternate", "tangent", "no-ordinary", "airborne", "water")
        assert len(rows(self.journal.path)) == 1
        assert fields == dict(control="right", state=True, pulse_ms=200,
                              witness=self.probes[-1], step_seq=self.fresh_source,
                              remaining=pytest.approx(1))
        original = json.loads(rows(self.journal.path)[0][2])
        assert "footing" not in original
        assert original["reflex_input"] == dict(source_seq=self.fresh_source, control="right", dx=1., dz=0.)
        self.sent.append("start")
        self.ack(key, "set_control")

    async def send_clear_controls(self, key, **fields):
        self.stop_action = key
        self.sent.append("stop")
        self.ack(key, "clear_controls")


@pytest.mark.parametrize("case", ["alternate", "tangent", "missing", "opposite", "guard", "hold", "no-ordinary", "qualified-missing", "airborne", "water"])
def test_directional_livebody_read_uses_actual_vector_and_single_writer(tmp_path, monkeypatch, case):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重。", []))
        child = DirectedReadChild(journal, case)
        body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))

        async def launch(*_args, **_kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        backend = PendingChoice(choose_move=False)
        stop, worker, session = await started(root, backend, body)
        try:
            await asyncio.wait_for(backend.selecting.wait(), 2)
            desired = (0., 1.) if case == "tangent" else (DIAGONAL, DIAGONAL)
            actual_checked = []

            def current(vector=None):
                if vector is not None:
                    actual_checked.append(vector)
                return case != "guard" or vector is None

            assert session.perception.body_frame.walk.direction_xz == (DIAGONAL, DIAGONAL)
            if case == "no-ordinary":
                # Normal WorldBody route has no current grant. The directional
                # read alone can obtain a fresh independent short proof.
                child.site = None
                child.emit("move")
                async with asyncio.timeout(2):
                    while session.perception.body_frame.walk is not None:
                        await asyncio.sleep(.01)
                assert not rows(journal.path)
            if case == "hold":
                body._hold = True
            result = await body.operate_reflex_retreat(desired, session.execution._ref(), current)
            if case in ("alternate", "tangent", "no-ordinary", "airborne", "water"):
                assert isinstance(result, ReflexMoveReceipt) and result.reason == "REFLEX_INPUT_RELEASED"
                assert child.sent == ["start", "stop"]
                assert journal.ready()
                [(req, state, raw)] = rows(journal.path)
                data = json.loads(raw)
                assert state == "NATIVE_MOVE_SETTLED" and data["reflex_input_released"] is True
                assert len(data["after"]) == 1 and data["control_release"]["action_id"] == req + ":stop"
                assert "quiet_start_seq" not in data
                assert actual_checked and set(actual_checked) == {(1., 0.)}
            else:
                assert result.reason == ("HOLD" if case == "hold" else
                                         "REFLEX_KNOWN_HAZARD" if case == "qualified-missing" else
                                         "REFLEX_INPUT_UNCONFIRMED" if case == "missing" else "STALE_TARGET")
                assert not child.sent and not rows(journal.path)
            assert child.read_direction == (None if case == "hold" else desired)
        finally:
            if case == "hold":
                body._hold = False
            backend.answer.set()
            child.finish.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
