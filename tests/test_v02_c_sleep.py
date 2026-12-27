"""Ordinary SELECT, Runtime, one reader and SQLite; Minecraft observations are scripted."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer import v02_sleep
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerSleepView,
    encode_sleep_effect,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.minecraft_dev import DevStartup
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_mineflayer_process_session import observation_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild

BED = (0, 64, 3)
SETTINGS = replace(CONFIG, life_view="v1", sleep=True)


class SleepChild(ScriptedChild):
    def __init__(self, journal, mode):
        self.sleep_case = mode
        self.phase = False
        self.ok = mode not in ("unsafe", "occupied")
        super().__init__(journal)
        self.started = SimpleNamespace(session_id="native", seq=0, config=SETTINGS)
        self.health = 20 if mode == "full" else 12
        self.emit("time")
        self.emit("health")

    def emit(self, kind, request_id=None):
        self.seq += 1
        data = json.loads(observation_line())
        data.update(session_id="native", seq=self.seq, kind=kind)
        if kind == "spawn":
            self.spawn_seq = self.seq
        other_bed = self.sleep_case == "other-bed" or (
            self.sleep_case == "wake-other-bed" and self.sent == ["sleep", "wake"]
        )
        sleeping_cell = (1, 64, 3) if other_bed else BED
        data["snapshot"].update(
            health=self.health, food=20, inventory=[],
            readiness=dict(hand=True, nearby=True),
            actor=dict(entity_id=10, spawn_seq=self.spawn_seq),
        )
        data["life_view"] = {"bed_reachable": self.ok}
        data["sleep"] = {
            "bed": list(BED) if self.ok and self.phase is False and not self.sent else None,
            "sleeping": self.phase,
            "at": list(sleeping_cell) if self.phase is True else None,
            "safe": self.sleep_case != "unsafe" and not (
                self.sleep_case == "danger" and self.phase is True
            ),
        }
        if request_id:
            data["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(data), life_view="v1", sleep=True))

    async def send_observe(self, key):
        self.probes.append(key)
        if ":sleep_end:" in key:
            if self.sleep_case == "natural":
                self.phase = False
            elif self.sleep_case == "split-wake":
                self.phase = None if key.endswith(":0") else False
        self.emit("probe", key)

    async def send_sleep_at_bed(self, key, *, witness, bed):
        [(op, target, state, evidence)] = records(self.journal)
        assert (op, target, state, evidence) == (
            "SLEEP", "bed:0:64:3", "PREPARED_UNRESOLVED", None
        )
        assert witness == self.probes[-1] and bed == BED
        self.sent.append("sleep")
        self.ack(key, "sleep_at_bed")
        if self.sleep_case != "ack-only":
            self.phase = True

    async def send_wake_self(self, key, *, witness):
        assert self.sent == ["sleep"] and self.phase is True
        assert witness == self.probes[-1]
        assert records(self.journal)[0][2] == "PREPARED_UNRESOLVED"
        self.sent.append("wake")
        self.ack(key, "wake_self")
        if self.sleep_case not in ("wake-ack-only", "wake-other-bed"):
            self.phase = False


class SelectSleep(MockBackend):
    def __init__(self, defer=False):
        self.offered = []
        self.defer = defer

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.offered.append(options)
        return next(k for k, option in options.items() if (
            k in identifiers and (self.defer and option == "DEFER" or not self.defer
                                  and option != "DEFER" and option["skill"]["skill_id"] == "SLEEP")
        ))


@pytest.mark.parametrize("mode", [
    "natural", "split-wake", "danger", "limit", "ack-only", "other-bed", "wake-ack-only",
    "wake-other-bed", "unsafe", "occupied", "full", "defer",
])
def test_sleep_is_an_observed_body_run_without_dream(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(v02_sleep, "_ENTER_TIMEOUT", 0.16)
    monkeypatch.setattr(v02_sleep, "_REST_TIMEOUT", 0.14)
    monkeypatch.setattr(v02_sleep, "_WAKE_TIMEOUT", 0.14)
    monkeypatch.setattr(v02_sleep, "_SAMPLE_DELAY", 0.025)
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))

    async def launch(*args, **kwargs):
        return child

    async def case():
        nonlocal child
        child = SleepChild(journal, "natural" if mode == "defer" else mode)
        body = LiveBody(SETTINGS, journal=journal, operations=frozenset({"SLEEP"}))
        backend = SelectSleep(defer=mode == "defer")
        stop, worker, session = await started(root, backend, body)
        try:
            if mode in ("unsafe", "occupied", "full", "defer"):
                if mode == "defer":
                    await until(lambda: bool(backend.offered))
                    assert any(option != "DEFER" and option["skill"]["skill_id"] == "SLEEP"
                               for option in backend.offered[0].values())
                else:
                    await until(lambda: session.perception.sequence >= 3)
                assert not child.sent and records(journal) == []
                return
            await until(lambda: events(session, "RUN_ENDED"))
            (ended,) = events(session, "RUN_ENDED")
            assert ended["skill_id"] == "SLEEP"
            assert len(child.readers) == 1 and not any(
                e["skill_id"] == "DREAM" for e in events(session, "RUN_STARTED")
            )
            assert child.sent == (["sleep", "wake"]
                                  if mode in ("danger", "limit", "wake-ack-only", "wake-other-bed") else ["sleep"])
            ((_, _, state, evidence),) = records(journal)
            if mode in ("natural", "split-wake", "danger", "limit"):
                assert state == "OBSERVED" and ended["outcome"] == "SUCCESS"
                assert ended["reason"] == "OBSERVED_SLEEP"
                facts = json.loads(evidence)
                assert facts["facts"]["bed"] == list(BED) and len(facts["acks"]) == len(child.sent)
                assert facts["facts"]["sleeping"] < facts["after"]
                assert session.perception.get("Sleeping").state.value == 0
                assert journal.ready()
            else:
                assert state == "PREPARED_UNRESOLVED" and ended["outcome"] == "UNKNOWN"
                assert not journal.ready() and body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    child = None
    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    asyncio.run(case())


def test_sleep_capability_and_protocol_are_explicit_and_exact():
    with pytest.raises(ValueError, match="unsupported"):
        DevStartup(25579, "SleepTrial", frozenset({"SLEEP"}), "off")
    start = DevStartup(25579, "SleepTrial", frozenset({"SLEEP"}), "off", life_view="v1")
    assert start.native(sleep=True).argv("bridge.mjs")[-2:] == ("--sleep", "observed")
    assert start.native().sleep is False
    assert json.loads(encode_sleep_effect(
        "req:sleep_at_bed", "sleep_at_bed", witness="req:before", bed=BED
    ))["bed"] == list(BED)
    for unsafe in ((0, 64, None), (False, 64, 3), (0, 2049, 3)):
        with pytest.raises(MineflayerAdapterProtocolError, match="sleep effect"):
            encode_sleep_effect("req", "sleep_at_bed", witness="req:before", bed=unsafe)
    with pytest.raises(MineflayerAdapterProtocolError, match="invalid bed/sleep observation"):
        MineflayerSleepView(None, True, None, True)
    with pytest.raises(MineflayerAdapterProtocolError, match="invalid bed/sleep observation"):
        MineflayerSleepView(BED, True, BED, True)
