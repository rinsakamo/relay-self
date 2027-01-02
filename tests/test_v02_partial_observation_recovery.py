"""CPU replay of a long partial-nearby tail, with explicit current-body requalification.

Native transport and motion are scripted, but ordinary Context/L1, actual host
START/STOP, Perception, effect journal, body fence and persistence are real.
"""

import asyncio
import json
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import OBSERVED_STEPS, parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import OPEN, incoming
from test_v02_b2_move import rows
from test_v02_observed_steps import CONFIGURED, WalkingChild

CONFIG = replace(CONFIGURED, look=True)
SCOPE = dict(level="minecraft:overworld", epoch=1)


class RecoveryChild(WalkingChild):
    def __init__(self, journal, *, first_unknown):
        self.complete = not first_unknown
        self.actor_seq = 1
        self.look_request = None
        self.look_reads = 0
        self.initial_loss = not first_unknown
        self.kind = None
        self.scope_epoch = 1
        super().__init__(journal, "recovery")
        self.started.config = CONFIG

    def emit(self, kind, request_id=None, *, site=None):
        self.seq += 1
        if kind == "spawn":
            self.actor_seq = self.seq
        row = incoming(self.seq, site=(site or self.site) if self.complete and kind not in ("death", "respawn", "spawn") else None,
                       kind=kind, z=self.z)
        snap = row["snapshot"]
        snap["actor"]["spawn_seq"] = self.actor_seq
        snap["health"] = self.health
        snap["readiness"] = dict(hand=True, nearby=self.complete and self.health > 0)
        snap["time"]["time_of_day"] = 100 + self.tick
        if kind not in ("death", "respawn") and self.health > 0:
            scope = SCOPE | {"epoch": self.scope_epoch}
            # An independently mapped local block is positive, not permission to alter it.
            snap["observed_objects"] = scope | {"blocks":[dict(x=1,y=64,z=int(self.z),block="stone")],"drops":[]}
            if not self.complete and self.kind:
                snap["nearby_entities"] = [dict(id=37,name=self.kind,type="hostile" if self.kind=="zombie" else "mob",
                    distance=2,position=dict(x=2.5,y=64,z=self.z),born_seq=self.actor_seq)]
                snap["nearby_entities_coverage"]["candidate_count"] = 1
            if not self.complete and kind not in ("spawn", "forcedMove"):
                view = scope | {"yaw":0}
                if self.look_request and request_id == f"{self.look_request}:after:0":
                    view["sample"] = {"witness": f"{self.look_request}:before", "entities":[]}
                    self.look_reads += 1
                snap["look_focus"] = view
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), move=OBSERVED_STEPS, look=True))

    async def send_observe(self, key, *, settled_step=None):
        if self.look_request and key == f"{self.look_request}:after:0":
            self.probes.append(key)
            self.emit("probe", key)
            self.look_request = None
            return
        if settled_step is not None and self.initial_loss:
            # Independent STOP happened; next observation has an incomplete
            # local registry and withdraws the prior grant, just as v17 did.
            self.initial_loss = False
            self.complete = False
        return await super().send_observe(key, settled_step=settled_step)

    async def send_observed_look(self, key, *, witness):
        assert key == witness.removesuffix(":before") + ":look_at_observed"
        self.look_request = witness.removesuffix(":before")
        self.sent.append("look_at_observed")
        self.ack(key, "look_at_observed")

    def restore_body(self):
        self.health = 0
        self.complete = False
        self.site = None
        self.emit("death")
        self.health = 20
        self.scope_epoch += 1
        self.emit("respawn")
        self.emit("spawn")

    def fresh(self):
        self.complete = True
        self.kind = None
        self.initial_loss = True
        self.site = dict(OPEN, source_seq=self.seq + 1)
        self.emit("move")


class RecordedBackend(MockBackend):
    def __init__(self):
        self.menus = []

    async def select(self, prompt, identifiers):
        self.menus.append(json.loads(prompt)["options"])
        return await super().select(prompt, identifiers)


def operations(menu):
    return {row["skill"]["operation"] for row in menu.values() if isinstance(row, dict)}


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("first_unknown", [False, True])
@pytest.mark.parametrize("frames", [32, 3565])
def test_partial_long_tail_preserves_observation_and_requalifies_without_timer(tmp_path, monkeypatch, restore, first_unknown, frames):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "周囲を確かめ、安全に移動したい。", []))
    child = RecoveryChild(journal, first_unknown=first_unknown)
    body = LiveBody(CONFIG, journal=journal, operations=frozenset({"MOVE", "LOOK", "REST"}))
    child.body = body
    model = RecordedBackend()

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)

    async def case():
        stop, worker, session = await started(root, model, body, explore_regions=False)
        p = session.perception
        try:
            await until(lambda: child.look_reads == 1)
            await until(lambda: any(e["skill_id"] == "LOOK" and e["outcome"] == "SUCCESS" for e in events(session, "RUN_ENDED")))
            moves_before = len(child.starts)
            assert moves_before == (0 if first_unknown else 1)
            assert not p.confirmed("NearbyReady") and p.confirmed("HandReady")
            assert p.get("Threat").state.value is None
            assert p.body_frame.observed_objects.blocks[0].block == "stone"
            assert p.body_frame.subject_origin is not None # independent exact current pose
            if restore:
                child.restore_body()
                await p.wait_through(child.seq)
                assert p.body_available and p.body_frame.subject_scope[1] == 2
                assert not p.confirmed("NearbyReady") and p.body_frame.walk is None
                child.emit("move")
                await until(lambda: child.look_reads == 2)
                await until(lambda: sum(e["skill_id"] == "LOOK" for e in events(session, "RUN_ENDED")) == 2)
            menus_before = len(model.menus)
            for _ in range(frames):
                child.emit("move")
                await p.wait_through(child.seq)
                assert not p.operation_ready("MOVE") and p.body_frame.walk is None
            assert child.sent.count("start") == moves_before
            assert len(model.menus) <= menus_before + 1  # no time-based repeated inspection
            # Positive current danger has priority as information, but no body grant is fabricated.
            child.kind = "zombie"
            child.emit("move")
            await p.wait_through(child.seq)
            assert p.get("Threat").state.value == 1 and not p.operation_ready("ATTACK")
            assert child.sent.count("start") == moves_before
            # Give a completely fresh current grant; no external wake/timer.
            child.fresh()
            await until(lambda: len(child.starts) == moves_before + 1)
            await until(lambda: sum(e["skill_id"] == "MOVE" for e in events(session, "RUN_ENDED")) == moves_before + 1)
            assert child.starts[-1] >= child.actor_seq and len(set(child.starts)) == len(child.starts)
            assert any("LOOK" in operations(m) for m in model.menus)
            assert any("MOVE" in operations(m) for m in model.menus)
            assert all(state == "NATIVE_MOVE_SETTLED" for _, state, _ in rows(journal.path))
            assert journal.ready() and not body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 5)
        assert body.restart_safe and child.process_returncode == 0

    asyncio.run(case())
