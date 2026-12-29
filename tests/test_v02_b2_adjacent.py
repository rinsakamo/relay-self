"""Negotiated body frames, ordinary L1 and real SQLite with synthetic child inputs only."""

import asyncio
import json
import math
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerStreamDecoder,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import Ref
from relay_v02.storage import create
from test_mineflayer_process_session import FakeProcess, observation_line, started_line
from test_v02_a2 import until
from test_v02_b1_compact_select import Recording
from test_v02_b1_stop import events, started
from test_v02_b2_live_move import CONFIG, ScriptedChild
from test_v02_b2_move import rows

CONFIGURED = replace(CONFIG, move="adjacent_once")
OPEN = dict(source_seq=2, dx=0, dz=1, issued=False)


def incoming(seq, *, site=None, kind="move", z=0.5):
    row = json.loads(observation_line())
    row.update(session_id="native", seq=seq, kind=kind)
    row["snapshot"].update(
        position=dict(x=0.5, y=64, z=z), health=20, food=20, inventory=[],
        readiness=dict(hand=False, nearby=True),
        actor=dict(entity_id=10, spawn_seq=1), footing=site,
    )
    return row


def test_negotiated_wire_requires_each_typed_site_and_no_legacy_trigger():
    decoder = MineflayerStreamDecoder()
    first = json.loads(started_line())
    first.update(session_id="native")
    first["config"].update(
        port=CONFIGURED.port, username=CONFIGURED.username, version="1.21.8", move="adjacent_once"
    )
    assert decoder.decode(json.dumps(first)).config == CONFIGURED
    with pytest.raises(MineflayerAdapterProtocolError):
        decoder.decode(json.dumps(dict(first, seq=1)))
    spawn = incoming(1, kind="spawn")
    assert decoder.decode(json.dumps(spawn)).snapshot.footing is None
    step = incoming(2, site=OPEN)
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(step))
    for bad in [
        dict(OPEN, source_seq=True), dict(OPEN, source_seq=0), dict(OPEN, source_seq=3),
        dict(OPEN, dx=True), dict(OPEN, dz=1.0), dict(OPEN, dz=0), dict(OPEN, dx=1),
        dict(OPEN, issued=0), dict(OPEN, extra="x"), {**OPEN, "coordinate": [1, 2]},
    ]:
        with pytest.raises(MineflayerAdapterProtocolError):
            decoder.decode(json.dumps(incoming(2, site=bad)))
    with pytest.raises(MineflayerAdapterProtocolError, match="duplicate"):
        decoder.decode(json.dumps(step).replace('"dz": 1', '"dz": -1, "dz": 1'))
    for name in ("actor", "readiness", "footing", "time"):
        invalid = incoming(2, site=OPEN)
        del invalid["snapshot"][name]
        with pytest.raises(MineflayerAdapterProtocolError):
            decoder.decode(json.dumps(invalid))
    assert decoder.decode(json.dumps(step)).snapshot.footing.source_seq == 2


def test_one_bound_write_only_no_coordinate_command():
    child = FakeProcess([])
    session = MineflayerProcessSession(child)
    args = dict(control="forward", state=True, pulse_ms=200, witness="a:before", remaining=1)
    for values in (
        dict(args, step_seq=0), dict(args, step_seq=True), dict(args, step_seq=2, witness=None),
        dict(args, step_seq=2, remaining=None), dict(args, step_seq=2, control="left"),
    ):
        with pytest.raises(MineflayerAdapterProtocolError):
            asyncio.run(session.send_set_control("a:start", **values))
    asyncio.run(session.send_set_control("a:start", **args, step_seq=2))
    assert [json.loads(line) for line in child.stdin.writes] == [
        dict(type="effect", effect="set_control", action_id="a:start", **args, step_seq=2)
    ]


class StepChild(ScriptedChild):
    """Real wire parser. All inputs below are test-only scalars, not a World claim."""

    def __init__(self, journal, test):
        self.test = test
        self.lateral, self.z = (0.401, 0.402) if test in ("edge", "lateral") else (0.5, 0.5)
        self.remaining = math.hypot(0.5 - self.lateral, 1.5 - self.z)
        super().__init__(journal)
        self.started.config = CONFIGURED
        self.emit("move", site=None if test == "unsupported" else OPEN)

    def emit(self, kind, request_id=None, *, site=None):
        self.seq += 1
        row = incoming(self.seq, site=site, kind=kind, z=self.z)
        row["snapshot"]["position"]["x"] = self.lateral
        row["snapshot"]["time"]["time_of_day"] = 100 + self.tick
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), move="adjacent_once"))

    async def send_observe(self, key):
        self.probes.append(key)
        if key.endswith(":before"):
            site = OPEN
            if self.test == "swapped":
                site = dict(OPEN, dx=1, dz=0)
            if self.test == "stale":
                site = None
        else:
            assert ":after:" in key
            self.tick += 20
            if self.test == "lateral":
                self.lateral = 0.5
            else:
                self.z = {"blocked": 0.5, "short": 0.91, "edge": 1.043819}.get(self.test, 1.141819)
            site = dict(OPEN, issued=True)
            if self.test == "lost":
                site = None
            if self.test == "foreign":
                site = dict(site, source_seq=3)
        self.emit("probe", key, site=site)

    async def send_set_control(self, key, **fields):
        (record,) = rows(self.journal.path)
        assert record[:2] == (key.split(":")[0], "PREPARED_UNRESOLVED")
        assert json.loads(record[2])["footing"] == OPEN
        assert fields == dict(
            control="forward", state=True, pulse_ms=200, witness=self.probes[-1],
            step_seq=2, remaining=pytest.approx(self.remaining),
        )
        self.sent.append("start")
        self.ack(key, "set_control")

    async def send_clear_controls(self, key, *, witness):
        assert witness == self.probes[-1]
        self.sent.append("stop")
        if self.test != "stop":
            self.ack(key, "clear_controls")


def script(monkeypatch, child):
    async def launch(config, **kwargs):
        assert config == CONFIGURED
        return child

    times = count(1_000_000_000, 220_000_000)
    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", times.__next__)


@pytest.mark.parametrize(
    "test,expected",
    [
        ("ok", "OBSERVED_ARRIVAL"), ("short", "OBSERVED_PROGRESS"),
        ("blocked", "NO_OBSERVED_PROGRESS"), ("lost", "TARGET_LOST"),
        ("edge", "OBSERVED_PROGRESS"), ("lateral", "NO_OBSERVED_PROGRESS"),
        ("stale", "STALE_TARGET"), ("swapped", "STALE_TARGET"),
        ("foreign", "HOLD"), ("stop", "HOLD"),
        ("decline", None), ("unsupported", None),
    ],
)
def test_one_normal_step_never_fabricates_shelter_or_reuses_a_grant(
    tmp_path, monkeypatch, test, expected
):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "一緒に遊ぼう。", []))
    body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
    with pytest.raises(ValueError, match="exclusive"):
        LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}), route=lambda _: None)
    child = StepChild(journal, test)
    script(monkeypatch, child)
    if test == "stop":
        monkeypatch.setattr(v02_move, "_RPC_S", 0.25)

    class Decide(Recording):
        async def select(self, prompt, labels):
            chosen = await super().select(prompt, labels)
            return labels[-1] if test == "decline" else chosen

    async def case():
        backend = Decide()
        stop, worker, session = await started(root, backend, body)
        try:
            p = session.perception
            await p.wait_through(2)
            if expected is not None:
                await until(lambda: events(session, "RUN_ENDED"))
                (event,) = events(session, "RUN_ENDED")
                assert event["target"] == "step:2" and event["reason"] == expected
                assert event["goal_id"] == "exploration:INSPECT:self"
            elif test == "decline":
                await until(lambda: session.execution.defers == 1)
            assert p.get("ReturnMargin").frame is None and p.get("AtShelter").frame is None
            assert len(backend.inputs) == int(test != "unsupported")
            if expected is None or expected == "STALE_TARGET":
                assert not rows(journal.path) and child.sent == []
                assert not body._hold
                return
            assert len(child.readers) == 1 and child.sent == ["start", "stop"]
            (_, state, evidence), = rows(journal.path)
            if expected == "HOLD":
                assert state == "PREPARED_UNRESOLVED" and not journal.ready()
                assert body._hold and not body.restart_safe
            else:
                assert state == "NATIVE_MOVE_SETTLED" and journal.ready()
                original = json.loads(evidence)["before"]
                assert original["footing"] == OPEN
                assert original["actor"] == dict(entity_id=10, spawn_seq=1)
                assert event["outcome"] == (
                    "UNKNOWN" if test == "lost"
                    else "FAILED" if test in ("blocked", "lateral") else "SUCCESS"
                )
            # A later identical or fresh-looking offer cannot authorize a second start.
            child.emit("move", site=OPEN)
            child.emit("move", site=dict(OPEN, source_seq=child.seq + 1))
            await p.wait_through(child.seq)
            ref = Ref(p.self_id, p.session_id, "run", "again")
            result = await body.operate("MOVE", "step:2", ref)
            assert result.reason in ("STALE_TARGET", "HOLD")
            assert child.sent == ["start", "stop"] and len(rows(journal.path)) == 1
            assert len(backend.inputs) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


@pytest.mark.parametrize("reason,outcome,at", [
    ("OBSERVED_ARRIVAL", "SUCCESS", 1),
    ("OBSERVED_PROGRESS", "SUCCESS", 0),
    ("NO_OBSERVED_PROGRESS", "FAILED", 0),
])
def test_only_current_same_source_and_typed_issued_evidence_can_prove_result(reason, outcome, at):
    from types import SimpleNamespace

    from relay_v02.decision import Skill
    from relay_v02.execution import Action
    from relay_v02.perception import Frame, Perception, State
    from relay_v02.plugins import ObservedReceipt, Receipt

    async def case(mode):
        p = Perception("self", "runtime")

        def see(seq, at, source, offered, tag=None):
            assert p.receive(Frame(
                p.self_id, p.session_id, seq, seq, (
                    State("AtStep", at), State("StepTarget", source),
                    State("StepOpen", offered), State("NearbyReady", 1),
                ), native_probe=tag,
            ))

        class TestBody:
            native_session = "native"

            async def operate(self, operation, target, ref):
                assert mode != "withdrawn"
                see(3, 0, 2, 1, "r:before" if mode != "wrong-tag" else "other:before")
                see(6, 1 - at if mode == "opposite" else at,
                    2 if mode != "changed" else 4, int(mode == "not-issued"))
                if mode == "generic":
                    return Receipt(ref, 6, "APPLIED")
                return ObservedReceipt(
                    ref, 6, reason, operation, target, "native", 3, 4, 5, outcome
                )

        see(2, 0, 2, 1)
        if mode == "withdrawn":
            see(3, None, None, None)
        action = Action(TestBody(), SimpleNamespace(perception=p))
        return await action.run(Skill("MOVE", "MOVE", "StepOpen", "step:2"), Ref(
            "self", "runtime", "run", "r"
        ))

    assert asyncio.run(case("valid")).outcome == outcome
    assert asyncio.run(case("withdrawn")).reason == "STALE_BINDING"
    for mode in ("wrong-tag", "changed", "not-issued", "generic", "opposite"):
        result = asyncio.run(case(mode))
        assert result.outcome == "UNKNOWN" and result.evidence is None
