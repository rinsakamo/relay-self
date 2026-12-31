"""Unified reflex ownership and independent readback, all CPU-only."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

from relay_v02.decision import Capability
from relay_v02.execution import Action, Execution
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import Ref
from relay_v02.state import Continuity
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_b2_counter_fixture import Choices, history, meter, setup_counter, train
from test_v02_b2_live_effects import records
from test_v02_b2_self_damage import enqueue


def test_current_release_rechecks_only_live_body_and_sets_pending_only_on_key_removal():
    p = Perception("self", "session")
    stop = asyncio.Event()
    cap = Capability(p, None)
    cap.operations = {"EAT", "ATTACK"}
    reads = []
    offered = set()

    def confirmed(operation, self_id, session_id):
        reads.append((operation, self_id, session_id))
        return operation in offered

    world = SimpleNamespace(confirmed_available=confirmed)
    cognition = SimpleNamespace(stop=stop, context=SimpleNamespace())
    owner = Execution(cap, cognition, Action(world, cap), Continuity())
    ref = Ref("self", "session", "run", "request")
    p.receive(meter(p, 1))
    owner._watch_busy("EAT", p.sequence)
    owner._watch_busy("ATTACK", p.sequence)
    offered.add("EAT")
    reads.clear()

    for bad, generation in (
        (replace(ref, self_id="other"), 0), (replace(ref, session_id="other"), 0), (ref, -1),
    ):
        owner.recheck_body_availability(bad, generation)
    stop.set()
    owner.recheck_body_availability(ref, 0)
    stop.clear()
    assert not reads and not owner.pending.is_set() and set(owner.busy) == {"EAT", "ATTACK"}

    owner.recheck_body_availability(ref, 0)
    assert owner.pending.is_set() and set(owner.busy) == {"ATTACK"}
    owner.pending.clear()
    owner.recheck_body_availability(ref, 0)
    assert not owner.pending.is_set()

    p.receive(Frame(p.self_id, p.session_id, 2, 2, (State("BodyHealth", 0),), body_change="DIED"))
    offered.add("ATTACK")
    reads.clear()
    owner.recheck_body_availability(ref, p.body_epoch)
    p.receive(replace(meter(p, 3, since=3), body_change="RESTORED"))
    owner.recheck_body_availability(ref, 0)  # Old body, SAME session.
    assert not reads and not owner.pending.is_set() and set(owner.busy) == {"ATTACK"}
    owner.recheck_body_availability(ref, p.body_epoch)
    assert owner.pending.is_set() and not owner.busy
    owner.pending.clear()
    reads.clear()
    owner.recheck_body_availability(ref, p.body_epoch)
    assert not reads and not owner.pending.is_set()

    # Publication ahead of registration remains safe via the existing read on BUSY latch.
    owner._watch_busy("EAT", p.sequence)
    assert owner.pending.is_set() and not owner.busy



def test_same_or_other_occurrence_is_not_a_second_response_while_counter_owns_body(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup_counter(root, monkeypatch)

    async def run():
        backend = Choices()
        stop, worker, session = await started(root, backend, body, explore_regions=False)
        pending, release = asyncio.Event(), asyncio.Event()
        try:
            await train(session, child, backend)
            original = child.send_attack_entity

            async def held(*args, **kwargs):
                pending.set()
                await release.wait()
                await original(*args, **kwargs)

            child.send_attack_entity = held
            hit = enqueue(child)
            await asyncio.wait_for(pending.wait(), 2)
            await session.perception.wait_through(enqueue(child).seq)
            await session.perception.wait_through(enqueue(child, source=9).seq)
            assert len(history(session.individual.continuity, "RUN_STARTED")) == 1
            assert child.sent == ["attack"] * 2
            release.set()
            await until(lambda: session.reflex.running is None)
            (end,) = history(session.individual.continuity, "RUN_ENDED")
            assert end["stimulus_sequence"] == hit.seq and end["reason"] == "OBSERVED_HIT"
            assert child.sent == ["attack"] * 3
            assert all(r[2] == "OBSERVED" for r in records(body.journal))
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
