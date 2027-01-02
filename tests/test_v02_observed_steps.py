"""Ordinary SELECT, settled physical authority, and a fresh witness on one body."""

import asyncio
import json
import subprocess
import sys
from dataclasses import replace
from itertools import count
from pathlib import Path

import pytest

from adapters.mineflayer import v02_live, v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    OBSERVED_STEPS,
    MineflayerAdapterProtocolError,
    encode_observe,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.decision import CURIOSITY_GOAL, STEP_GOAL, VERIFY_GOAL
from relay_v02.minecraft_dev import DevStartup
from relay_v02.plugins import Ref
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import OPEN, incoming
from test_v02_b2_live_move import CONFIG, ScriptedChild
from test_v02_b2_move import rows
from test_v02_c2_question import QuestionBackend

CONFIGURED = replace(CONFIG, move=OBSERVED_STEPS)
# The previously observed settled displacement from a normal 200 ms pulse.
STRIDE = 0.6418188768690334


class WalkingChild(ScriptedChild):
    """Synthetic transport; real typed protocol, Runtime and effect journal."""

    def __init__(self, journal, mode):
        self.z = 0.5
        self.site = None
        self.starts = []
        self.followups = []
        self.case = mode
        self.moved = False
        self.body = None
        super().__init__(journal)
        self.started.config = CONFIGURED
        self.site = OPEN
        self.emit("move")

    def emit(self, kind, request_id=None, *, site=None):
        self.seq += 1
        row = incoming(self.seq, site=site or self.site, kind=kind, z=self.z)
        snapshot = row["snapshot"]
        snapshot["time"]["time_of_day"] = 100 + self.tick
        if self.followups and self.case == "normal":
            snapshot["environment_features"] = [
                {"kind": "chest", "bearing": "left", "distance": 3}
            ]
            snapshot["observed_objects"] = {
                "level": "minecraft:overworld",
                "epoch": 1,
                "blocks": [{"x": 1, "y": 65, "z": 3, "block": "chest"}],
                "drops": [],
            }
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), move=OBSERVED_STEPS))

    async def send_observe(self, key, *, settled_step=None):
        self.probes.append(key)
        if settled_step is not None:
            assert self.body._busy and key.endswith(":next")
            assert settled_step == self.starts[-1]
            # Refuse a test that lets publication follow only STOP ACK.
            entries = rows(self.journal.path)
            assert len(entries) == len(self.starts)
            assert all(state == "NATIVE_MOVE_SETTLED" for _, state, _ in entries)
            assert self.journal.ready()
            self.followups.append((settled_step, self.seq + 1, self.z))
            if self.case == "lost-next":
                return
            if self.case == "replayed-source":
                self.site = dict(self.site, issued=False)
            else:
                self.site = dict(OPEN, source_seq=self.seq + 1)
        elif ":after:" in key:
            self.tick += 20
            if not self.moved and self.case != "stalled":
                self.z += STRIDE
            self.moved = True
        else:
            assert key.endswith(":before")
        self.emit("probe", key)

    async def send_set_control(self, key, **fields):
        records = rows(self.journal.path)
        ready = [(state, json.loads(payload)) for _, state, payload in records]
        pending, = [payload for state, payload in ready if state == "PREPARED_UNRESOLVED"]
        assert pending["footing"] == self.site
        assert fields == dict(
            control="forward", state=True, pulse_ms=200, witness=self.probes[-1],
            step_seq=self.site["source_seq"], remaining=pytest.approx(1),
        )
        assert self.site["source_seq"] not in self.starts
        self.starts.append(self.site["source_seq"])
        self.site = dict(self.site, issued=True)
        self.moved = False
        self.sent.append("start")
        self.ack(key, "set_control")

    async def send_clear_controls(self, key, *, witness):
        assert witness == self.probes[-1]
        self.sent.append("stop")
        if self.case != "lost-stop":
            self.ack(key, "clear_controls")


class Decide(QuestionBackend):
    def __init__(self, mode):
        super().__init__(result={"result": {"question": "チェストの周りは？", "hypotheses": [{
            "claim": "近づくと先まで見えるかもしれない",
            "prediction": "一歩先から未観測の範囲を観測する",
            "check": {"kind": "INSPECT_NEAR", "observation_ref": "obs:1"},
        }]}})
        self.walk_mode = mode

    def _http(self, path, payload=None):
        response = super()._http(path, payload)
        if path == "/v1/chat/completions" and "grammar" in payload:
            options = self.selects[-1]["options"]
            if len(self.selects) == 1:
                target = STEP_GOAL
            elif self.walk_mode == "normal" and len(self.selects) <= 3:
                target = CURIOSITY_GOAL if len(self.selects) == 2 else VERIFY_GOAL
            else:
                target = None
            option = next(
                (key for key, value in options.items() if isinstance(value, dict)
                 and value["goal_id"] == target),
                next(key for key, value in options.items() if value == "DEFER"),
            )
            response["choices"][0]["message"]["content"] = option
        return response


def setup(tmp_path, monkeypatch, mode):
    path = tmp_path / "self"
    journal = EffectJournal.create(path / "world.sqlite3", create(path, "周囲をよく見る。", []))
    child = WalkingChild(journal, mode)
    world = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
    child.body = world

    async def launch(config, **kwargs):
        assert config == CONFIGURED
        return child

    times = count(1_000_000_000, 220_000_000)
    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", times.__next__)
    if mode == "lost-stop":
        monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
    elif mode == "lost-next":
        monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)
    return path, journal, child, world


def test_mock_cli_does_not_require_repository_local_adapters(tmp_path):
    # Installed packages contain src/, not the repository's adapters/ tree.
    src = Path(__file__).resolve().parents[1] / "src"
    script = """
import sys
from importlib.abc import MetaPathFinder

class WithoutAdapters(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "adapters" or fullname.startswith("adapters."):
            raise ModuleNotFoundError("no repository adapters in wheel", name=fullname)

sys.meta_path.insert(0, WithoutAdapters())
sys.path.insert(0, sys.argv[1])
from relay_v02.cli import main
sys.argv[:] = ["relay", "--help"]
main()
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(src)], cwd=tmp_path,
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("usage: relay ")


def test_negotiated_observe_does_not_add_a_world_operation():
    world = DevStartup(CONFIG.port, CONFIG.username, frozenset({"MOVE"}), "off", OBSERVED_STEPS)
    assert world.native(move=world.move) == CONFIGURED
    assert json.loads(encode_observe("x:next", settled_step=2, move=OBSERVED_STEPS)) == {
        "type": "observe", "request_id": "x:next", "settled_step": 2,
    }
    for mode in ("off", "adjacent_once", "home_corridor"):
        with pytest.raises(MineflayerAdapterProtocolError):
            encode_observe("x:next", settled_step=2, move=mode)
    for key, source in ((None, 2), ("x:before", 2), ("x:next", True), ("x:next", 0)):
        with pytest.raises(MineflayerAdapterProtocolError):
            encode_observe(key, settled_step=source, move=OBSERVED_STEPS)


def test_normal_move_then_real_bound_question_and_a_separate_verified_move(tmp_path, monkeypatch):
    path, journal, child, world = setup(tmp_path, monkeypatch, "normal")

    async def scenario():
        backend = Decide("normal")
        # Exercise independently qualified short-step MOVE, not the frontier profile.
        stop, worker, session = await started(path, backend, world, explore_regions=False)
        seen = []

        def offered(frame):
            if frame.adjacent_direction:
                seen.append((frame.sequence, world._busy))

        unsub = session.perception.subscribe_frames(offered)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 3)
            await until(lambda: session.execution.defers == 1)
            results = events(session, "RUN_ENDED")
            physical = [e for e in results if e["skill_id"] == "MOVE"]
            assert [e["goal_id"] for e in physical] == [STEP_GOAL, VERIFY_GOAL]
            assert [e["reason"] for e in physical] == ["OBSERVED_ARRIVAL", "OBSERVED_PROGRESS"]
            assert child.sent == ["start", "stop", "start", "stop"]
            assert len(child.starts) == len(set(child.starts)) == 2
            assert child.followups[0] == (2, child.starts[1], pytest.approx(0.5 + STRIDE))
            assert child.followups[1][2] == pytest.approx(0.5 + 2 * STRIDE)
            request, = backend.requests
            prompt = json.loads(request["messages"][1]["content"])
            assert prompt["observed_objects"] == [{"observed_block": "chest", "ref": "obs:1"}]
            first_question, = [e for e in results if e["skill_id"] == "QUESTION"]
            assert first_question["inspection_offered"]
            assert physical[1]["inspection_question_id"] == first_question["question_id"]
            assert backend.selects[-1]["options"]
            fresh_sources = {source for _, source, _ in child.followups}
            assert [(source, busy) for source, busy in seen if source in fresh_sources] == [
                (source, False) for source in sorted(fresh_sources)
            ]
            assert len(child.readers) == 1 and journal.ready()
            ref = Ref(session.perception.self_id, session.session_id, "stale", "stale")
            assert (await world.operate("MOVE", "step:2", ref)).reason == "STALE_TARGET"
            assert child.sent == ["start", "stop", "start", "stop"]
        finally:
            unsub()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "mode,why,next_count",
    [
        ("stalled", "NO_OBSERVED_PROGRESS", 0),
        ("lost-stop", "HOLD", 0),
        ("replayed-source", "OBSERVED_ARRIVAL", 1),
        ("lost-next", "OBSERVED_ARRIVAL", 1),
    ],
)
def test_no_extra_move_when_progress_or_the_fresh_grant_is_missing(
    tmp_path, monkeypatch, mode, why, next_count,
):
    path, journal, child, world = setup(tmp_path, monkeypatch, mode)

    async def scenario():
        backend = Decide(mode)
        # Exercise independently qualified short-step MOVE, not the frontier profile.
        stop, worker, session = await started(path, backend, world, explore_regions=False)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            event, = events(session, "RUN_ENDED")
            assert event["reason"] == why
            assert (child.starts, len(child.followups)) == ([2], next_count)
            assert child.sent == ["start", "stop"]
            assert len(rows(journal.path)) == 1
            assert journal.ready() == (mode != "lost-stop")
            if mode == "lost-stop":
                # The previous positive frame is still the last accepted observation.
                # Missing STOP must not manufacture a newer one or admit another START.
                assert world._hold and not world.confirmed_available(
                    "MOVE", session.individual.self_id, session.session_id,
                )
                ref = Ref(session.individual.self_id, session.session_id, "retry", "retry")
                assert (await world.operate("MOVE", "step:2", ref)).reason == "HOLD"
                assert child.sent == ["start", "stop"]
            else:
                assert session.perception.body_frame.adjacent_direction is None
            if mode == "lost-next":
                assert not world._hold
                child.emit("probe", child.probes[-1], site=dict(OPEN, source_seq=child.seq + 1))
                await session.perception.wait_through(child.seq)
                # This late reply is a new unissued Native grant, not an
                # effect receipt. The ordinary L1 may now decide again.
                assert session.perception.body_frame.adjacent_direction is not None
                await until(lambda: session.execution.defers == 1)
                assert child.sent == ["start", "stop"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
