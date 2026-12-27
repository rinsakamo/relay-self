import asyncio
import json
from dataclasses import replace

from adapters.mineflayer.python_protocol import MineflayerActor, parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_return import ShelterReadback, ShelterReturn
from adapters.mineflayer.v02_return_evidence import (
    adjacent_readback,
    native_probe_return,
    settled_adjacent_timing,
)
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import CONFIGURED, StepChild, incoming, script
from test_v02_b2_move import rows

PAD = (0, 64, 1)
SITE = "registered-home"
WORLD, LEVEL = "fixture-world", "minecraft:overworld"
SCOPE = dict(world=WORLD, level=LEVEL)


def settled_step(root, monkeypatch, mode="ok"):
    self_id = create(root, "fixture", [])
    journal = EffectJournal.create(root / "world.sqlite3", self_id)
    child = StepChild(journal, mode)
    script(monkeypatch, child)

    async def exercise():
        body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            return session.session_id
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    return journal, asyncio.run(exercise())


def test_measured_adjacent_travel_does_not_authorize_or_establish_home(tmp_path, monkeypatch):
    journal, session = settled_step(tmp_path / "self", monkeypatch)
    [(request, state, raw)] = rows(journal.path)
    proof = json.loads(raw)
    sample = settled_adjacent_timing(journal.path, journal.self_id, session, "native", request, **SCOPE)
    assert state == "NATIVE_MOVE_SETTLED" and sample is not None
    assert sample.ticks == proof["after"][-1]["tick"] - proof["before"]["tick"]
    assert sample.ticks > 0 and sample.pad == PAD

    data = incoming(sample.after_sequence + 2)
    data["snapshot"].pop("footing")
    # One later synthetic snapshot under the same attachment, not a second movement.
    data["snapshot"]["time"].update(time_of_day=500, is_day=True)
    current = parse_mineflayer_line(json.dumps(data))
    witness = ShelterReadback(
        WORLD, LEVEL, current.session_id, current.seq, current.request_id,
        current.snapshot.actor, SITE, True, False,
    )

    def project(report, observed=current, timing=sample):
        route = ShelterReturn(WORLD, LEVEL, 1100, 100, adjacent_readback(lambda _: report, timing))
        return route.project(observed, clock_current=True)

    fix = project((witness, PAD, True))
    assert fix is not None and fix.direction == "forward" and fix.arrived is False
    assert fix.return_margin == min(20, max(0, 6 - (sample.ticks + 99) // 100))
    assert project(None) is None
    assert project((replace(witness, usable=None), PAD, True)) is None
    assert project((replace(witness, present=None), PAD, True)) is None
    assert project((replace(witness, sequence=current.seq - 1), PAD, True)) is None
    assert project((replace(witness, level="other"), PAD, True)) is None
    # A currently witnessed outside position is not contradicted by missing travel evidence.
    for report, timing in [
        ((witness, PAD, None), sample), ((witness, (0, 64, 2), True), sample),
        ((witness, PAD, True), None),
    ]:
        outside = project(report, timing=timing)
        assert outside is not None and outside.arrived is False and outside.return_margin is None

    foreign = replace(current, snapshot=replace(current.snapshot, actor=MineflayerActor(11, 1)))
    foreign_site = replace(witness, actor=foreign.snapshot.actor)
    assert project((foreign_site, PAD, True), foreign).return_margin is None
    # A recorded calibration can be reused in the same World after attachment
    # change; only its duration transfers. The current actor still needs its own read.
    rejoined = replace(foreign, session_id="new-native", seq=2)
    rejoined_site = replace(foreign_site, native_session=rejoined.session_id,
                            sequence=rejoined.seq)
    assert project((rejoined_site, PAD, True), rejoined).return_margin == fix.return_margin
    assert project((witness, PAD, True), rejoined) is None
    assert project((rejoined_site, PAD, True), rejoined,
                   replace(sample, world="different-world")).return_margin is None
    old = replace(current, seq=sample.after_sequence)
    old_site = replace(witness, sequence=old.seq)
    assert project((old_site, PAD, True), old).return_margin is None
    arrived = project((replace(witness, present=True), PAD, None), timing=None)
    assert arrived.arrived and arrived.return_margin is None
    data["life_view"] = {
        "bed_reachable": None,
        "home_access": dict(level=LEVEL, pad=list(PAD), present=False, forward_clear=True),
    }
    native = parse_mineflayer_line(json.dumps(data), life_view="paper_home_return_v1")
    assert native_probe_return(WORLD, LEVEL, 1100, 100, sample).project(
        native, clock_current=True,
    ) == fix.__class__(fix.native_session, fix.sequence, "pad:0:64:1", fix.direction,
                       fix.remaining, fix.return_margin, False)
    assert rows(journal.path) == [(request, state, raw)]


def test_settled_move_short_of_the_pad_is_not_a_travel_sample(tmp_path, monkeypatch):
    journal, session = settled_step(tmp_path / "self", monkeypatch, mode="short")
    [(request, state, _)] = rows(journal.path)
    assert state == "NATIVE_MOVE_SETTLED"
    assert settled_adjacent_timing(journal.path, journal.self_id, session, "native", request, **SCOPE) is None
    assert settled_adjacent_timing(journal.path, "other", session, "native", request, **SCOPE) is None
    assert settled_adjacent_timing(journal.path, journal.self_id, session, "old", request, **SCOPE) is None
