"""One ordinary LOOK through Runtime, native correlation and the existing journal."""

import asyncio
import json
from dataclasses import replace
from threading import Event

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerObservation,
    MineflayerStreamDecoder,
    encode_observed_look,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal, perform_effect
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_look import look_binding
from adapters.mineflayer.v02_move import MoveHold, StaleBeforeDispatch
from adapters.mineflayer.v02_native import NativeChannel
from relay_v02.look import LOOK_GOAL, LOOK_REASON
from relay_v02.minecraft_dev import configured_world
from relay_v02.plugins import MockBackend, Ref
from relay_v02.storage import create
from test_mineflayer_process_session import observation_line, started_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild

FOCUS = dict(level="minecraft:overworld", epoch=1, yaw=0)
TERRAIN_CHEST = dict(kind="chest", x=1, y=64, z=-7, block="chest")


def distant(position, **updates):
    return dict(id=11, kind="sheep", born_seq=1, x=position["x"], y=position["y"],
                z=position["z"] - 23) | updates


def test_look_protocol_has_no_raw_angle_target_and_rejects_scope_mismatch():
    begin = json.loads(started_line())
    begin["config"].update(port=25579, version="1.21.8", look=True)
    stream = MineflayerStreamDecoder()
    assert stream.decode(json.dumps(begin)).config.look
    frame = json.loads(observation_line())
    snap = frame["snapshot"]
    snap.update(actor=dict(entity_id=1, spawn_seq=1), readiness=dict(hand=True, nearby=True),
                look_focus=FOCUS.copy())
    assert stream.decode(json.dumps(frame)).snapshot.look_focus.target.startswith("look:1:")
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(frame))  # Not negotiated.
    positive = distant(snap["position"])
    frame.update(kind="probe", request_id="r:after:0")
    snap["look_focus"] = FOCUS | {"sample": {"witness": "r:before", "entities": [positive]}}
    assert parse_mineflayer_line(json.dumps(frame), look=True).snapshot.look_focus.entities[0].kind == "sheep"
    invalid_samples = [
        [positive, positive], [positive | {"id": 1}], [positive | {"born_seq": 25}],
        [positive | {"z": snap["position"]["z"] - 16}],
        [positive | {"z": snap["position"]["z"] - 41}],
        [positive | {"x": snap["position"]["x"] + 20}],
        [positive | {"z": snap["position"]["z"] + 23}], [positive | {"kind": "unknown"}],
        [positive | {"visibility": "rendered"}],
    ]
    for rows in invalid_samples:
        snap["look_focus"]["sample"]["entities"] = rows
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(frame), look=True)
    snap["look_focus"]["sample"]["entities"] = [positive]
    for bad_shape in (dict(kind="move"), dict(request_id="q:after:0"), dict(request_id="r:after:1")):
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(frame | bad_shape), look=True)
    assert json.loads(encode_observed_look("r:look_at_observed", "r:before")) == dict(
        type="effect", action_id="r:look_at_observed", effect="look_at_observed", witness="r:before",
    )
    with pytest.raises(MineflayerAdapterProtocolError):
        encode_observed_look("foreign:look_at_observed", "r:before")

    settings = {"world": "minecraft_dev", "minecraft_dev": dict(
        isolated_dev=True, port=25579, username="RelayTrial", operations=["LOOK"], chat="off",
    ), "llama_cpp": dict(profile="known", budget={})}
    assert "LOOK" in configured_world(settings, "llama_cpp").operations


class LookChild(ScriptedChild):
    def __init__(self, journal, mode):
        self.mode_result = mode
        self.looked = False
        self.samples = 0
        super().__init__(journal)
        self.started.config = replace(CONFIG, look=True)

    async def receive(self):
        msg = await super().receive()
        if not isinstance(msg, MineflayerObservation) or msg.kind == "death":
            return msg
        payload = json.loads(observation_line())
        payload.update(session_id=msg.session_id, seq=msg.seq, kind=msg.kind)
        snap = payload["snapshot"]
        snap.update(actor=dict(entity_id=10, spawn_seq=self.spawn_seq),
                    readiness=dict(hand=True, nearby=self.mode_result != "partial"))
        if msg.request_id is not None:
            payload["request_id"] = msg.request_id
        if msg.kind == "forcedMove":
            if self.mode_result in ("during-reserve", "after-ack"):
                snap["position"]["x"] += 1
        else:
            observed = bool(self.looked and (msg.request_id or "").endswith(":after:0"))
            if observed and self.mode_result == "moved":
                snap["position"]["x"] += 1
            view = FOCUS.copy()
            if observed and self.mode_result != "ack-only":
                self.samples += 1
                request = msg.request_id.removesuffix(":after:0")
                if self.mode_result == "other-epoch":
                    view["epoch"] = 2
                if self.mode_result == "other-heading":
                    view["yaw"] = 0.01
                empty = self.mode_result in ("empty", "wall-only", "terrain-only")
                view["sample"] = dict(witness=request + ":before",
                                      entities=[] if empty else [distant(snap["position"])])
                if self.mode_result in ("terrain", "terrain-only"):
                    view["sample"]["terrain"] = [TERRAIN_CHEST]
                if self.mode_result in ("wall", "wall-only"):
                    view["sample"]["front_surface"] = dict(block="stone", x=1, y=65, z=-1, distance=2)
            snap["look_focus"] = view
        return parse_mineflayer_line(json.dumps(payload), look=True)

    async def send_observe(self, key):
        self.probes.append(key)
        self.emit("probe", key)

    async def send_observed_look(self, key, *, witness):
        assert key == witness.removesuffix(":before") + ":look_at_observed"
        assert witness == self.probes[-1]
        assert records(self.journal)[-1][2:] == ("PREPARED_UNRESOLVED", None)
        self.sent.append("look_at_observed")
        if self.mode_result == "stopping":
            await asyncio.Future()
        self.ack(key, "look_at_observed")
        self.looked = True
        if self.mode_result in ("after-ack", "after-ack-same-position"):
            self.force()

    def force(self):
        self.emit("forcedMove")
        self.emit("move")


class Defer(MockBackend):
    def __init__(self):
        super().__init__()
        self.calls = 0

    async def select(self, prompt, identifiers):
        self.calls += 1
        options = json.loads(prompt)["options"]
        assert any(isinstance(row, dict) and row["skill"]["skill_id"] == "LOOK"
                   for row in options.values())
        return next(key for key, row in options.items() if row == "DEFER")


@pytest.mark.parametrize("mode", ("passed", "partial", "empty", "wall", "wall-only", "terrain",
                                  "terrain-only", "ack-only", "other-epoch", "other-heading",
                                  "moved", "stopping", "defer"))
def test_live_look_is_selectable_once_and_ack_never_proves_sight(tmp_path, monkeypatch, mode):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
        child = LookChild(journal, mode)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        backend = Defer() if mode == "defer" else MockBackend()
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"LOOK"}))
        stop, worker, session = await started(root, backend, body)
        try:
            if mode == "defer":
                await until(lambda: session.execution.cognition.latest is not None and backend.calls == 1)
                for _ in range(6):
                    child.emit("move")
                await until(lambda: session.perception.sequence == child.seq)
                assert child.sent == [] and records(journal) == [] and backend.calls == 1
                return
            if mode == "stopping":
                await until(lambda: child.sent == ["look_at_observed"])
                stop.set()
                await asyncio.wait_for(worker, 2)
            else:
                await until(lambda: bool(events(session, "RUN_ENDED")))
            result, = events(session, "RUN_ENDED")
            op, _, state, proof = records(journal)[0]
            assert op == "LOOK" and child.sent == ["look_at_observed"] and len(child.readers) == 1
            if mode in ("passed", "partial", "empty", "wall", "wall-only", "terrain", "terrain-only"):
                assert (result["reason"], result["outcome"], state) == (LOOK_REASON, "SUCCESS", "OBSERVED")
                facts = json.loads(proof)["facts"]
                assert journal.ready() and facts["scope"] == "POSITIVE_ONLY"
                assert [row["kind"] for row in facts["entities"]] == (
                    ["sheep"] if mode in ("passed", "partial", "wall", "terrain") else []
                )
                expected_types = ([["entity","sheep"]] if mode in ("passed","partial","wall","terrain") else [])
                if mode in ("wall","wall-only"):
                    expected_types.append(["block","stone"])
                if mode in ("terrain","terrain-only"):
                    expected_types.append(["block",TERRAIN_CHEST["block"]])
                assert result["native_evidence"].get("observed_types", []) == expected_types
                if mode in ("wall", "wall-only"):
                    assert facts["front_surface"] == dict(block="stone", x=1, y=65, z=-1, distance=2)
                else:
                    assert "front_surface" not in facts
                assert child.samples == 1 and len([p for p in child.probes if ":after:" in p]) == 1
                frame = session.perception.body_frame
                if mode == "partial":
                    # Successful LOOK is only a positive read. It confers no
                    # nearby completeness, MOVE, DIG or attack authority.
                    assert not session.perception.confirmed("NearbyReady")
                    assert all(not session.perception.operation_ready(op)
                               for op in ("MOVE", "DIG", "PLACE", "ATTACK", "ACQUIRE", "SWIM"))
                assert frame.observed_objects is None and not frame.observed_entity_kinds
                if mode in ("terrain", "terrain-only"):
                    assert facts["terrain"] == [TERRAIN_CHEST]
                    assert tuple(row.kind for row in frame.look_focus.terrain) == ("chest",)
                    assert not frame.environment_features
                else:
                    assert "terrain" not in facts
                for _ in range(6):
                    child.emit("move")
                await until(lambda: session.perception.sequence == child.seq)
                assert child.sent == ["look_at_observed"] and len(events(session, "RUN_ENDED")) == 1
            else:
                assert (result["reason"], state, proof) == (
                    "CANCELLED_AFTER_DISPATCH" if mode == "stopping" else "HOLD",
                    "PREPARED_UNRESOLVED", None,
                )
                assert not journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


@pytest.mark.parametrize("timing", ("during-reserve", "after-ack", "after-ack-same-position",
                                    "before-probe"))
def test_live_look_rejects_intervening_server_correction_even_when_pose_returns(
    tmp_path, monkeypatch, timing,
):
    async def scenario():
        root = tmp_path / "self"
        self_id = create(root, "fixture", [])
        journal = EffectJournal.create(root / "world.sqlite3", self_id)
        child = LookChild(journal, timing)
        channel = NativeChannel(child)
        restored = Event()
        seen = []

        async def read():
            while True:
                row = await channel.read()
                channel.accept(row)
                seen.append(row)
                if row.kind == "move":
                    restored.set()

        reader = asyncio.create_task(read())
        try:
            await until(lambda: channel.live)
            if timing == "before-probe":
                child.force()
                await until(restored.is_set)
            if timing == "during-reserve":
                loop = asyncio.get_running_loop()
                prepare = journal.prepare_effect

                def reserve(*args):
                    prepare(*args)
                    loop.call_soon_threadsafe(child.force)
                    # Establish accepted correction and ordinary return during
                    # the real joined SQLite reservation, not an arbitrary delay.
                    assert restored.wait(1)

                monkeypatch.setattr(journal, "prepare_effect", reserve)

            target = channel.latest.snapshot.look_focus.target
            ref = Ref(self_id, "runtime", "run", "request")
            def valid(row):
                return look_binding(row, target) is not None

            if timing == "before-probe":
                result = await perform_effect(channel, journal, ref, "LOOK", target, valid)
                assert result.reason == LOOK_REASON and journal.ready()
            elif timing == "during-reserve":
                with pytest.raises(StaleBeforeDispatch, match="LOOK.*corrected"):
                    await perform_effect(channel, journal, ref, "LOOK", target, valid)
                assert not records(journal) and journal.ready()
            else:
                with pytest.raises(MoveHold, match="LOOK.*corrected"):
                    await perform_effect(channel, journal, ref, "LOOK", target, valid)
                assert records(journal)[0][2:] == ("PREPARED_UNRESOLVED", None)
                assert not journal.ready()
            before = next(row for row in seen if row.kind == "probe")
            forced = next(row for row in seen if row.kind == "forcedMove")
            returned = next(row for row in seen if row.kind == "move")
            assert returned.snapshot.position == before.snapshot.position
            assert (forced.snapshot.position == before.snapshot.position) == (
                timing in ("after-ack-same-position", "before-probe")
            )
            assert (before.seq > forced.seq) == (timing == "before-probe")
            assert channel.live and channel.epoch == 1  # LOOK-only, no body reset.
            assert child.sent == ([] if timing == "during-reserve" else ["look_at_observed"])
            if timing.startswith("after-ack"):
                assert seen[-1].snapshot.look_focus.witness == "request:before"
                assert seen[-1].snapshot.position == before.snapshot.position
        finally:
            reader.cancel()
            with pytest.raises(asyncio.CancelledError):
                await reader

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("mode", "pose_changed", "tight"),
    [("passed", False, False), ("terrain", False, False), ("terrain-only", False, False),
     ("terrain", True, False), ("terrain", False, True)],
)
def test_far_look_is_optional_once_only_context_not_a_target_grant(
    tmp_path, monkeypatch, mode, pose_changed, tight,
):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "試験", []))
        child = LookChild(journal, mode)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"LOOK"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            context = session.execution.cognition.context
            assert context._recent_look is not None
            seq = context._recent_look[0]
            assert LOOK_GOAL not in session.execution.capability.goals
            assert context.compile(4096) is None  # An observation alone never triggers OPTIONS.
            next_view = replace(session.perception.body_frame, sequence=seq + 1, native_probe=None)
            next_view = replace(next_view, look_focus=replace(
                next_view.look_focus, witness=None, entities=(), terrain=(),
            ))
            assert session.perception.receive(next_view)
            assert LOOK_GOAL not in session.execution.capability.goals  # Repeating the same eligible pose stays quiet.
            # The next independently opened ordinary option supplies the prompt.
            context.capability.operations = frozenset({"LOOK", "EAT"})
            from relay_v02.perception import State

            p = session.perception
            focus = replace(next_view.look_focus, yaw=0.01) if pose_changed else next_view.look_focus
            assert p.receive(replace(
                next_view, sequence=seq + 2, look_focus=focus,
                percepts=(State("BodyHealth", 20), State("BodyHunger", 10),
                          State("Inventory", 1, "bread"), State("HandReady", 1), State("NearbyReady", 1)),
            ))
            pending = context._recent_look
            prompt, options, _ = context.compile(4096)
            parsed = json.loads(prompt)
            assert {option.skill.operation for option in options.values() if option} == {"EAT"}
            if pose_changed:
                assert pending is None and "recent_look" not in parsed
            else:
                expected = {
                    "sample_sequence": seq,
                    "entities": [] if mode == "terrain-only" else [{"kind": "sheep", "distance": 23.0}],
                }
                if mode in ("terrain", "terrain-only"):
                    expected["terrain"] = [
                        {"kind": "chest", "block": "chest", "distance": 8.5, "bearing": "front"},
                    ]
                assert parsed["recent_look"] == expected
            assert "recent_look" not in json.loads(context.compile(4096)[0])
            if tight:
                # Reuse the optional fixture input solely to compare the fit.
                # New optional action costs must not crowd out older LOOK
                # evidence; keep the historical compact window itself strict.
                for option in parsed["options"].values():
                    if isinstance(option, dict):
                        for field in ("resource_requirements", "costs", "risks"):
                            option.pop(field, None)
                del parsed["recent_look"]["terrain"]
                limit = len(json.dumps(parsed, ensure_ascii=False, separators=(",", ":")))
                context._recent_look = pending
                bounded = context.compile(limit)[0]
                assert len(bounded) <= limit and json.loads(bounded) == parsed
                assert "recent_look" not in json.loads(context.compile(4096)[0])
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())
