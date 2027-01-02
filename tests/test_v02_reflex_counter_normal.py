"""Normal-world reaction counter: only real comparable local exchange evidence."""
import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.experience_confidence import OBSERVED_HALF_LIFE_MS
from relay_v02.perception import DamageEvent, Frame
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from relay_v02.subject_appraisal import SubjectAppraisal
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_combat_appraisal import damage, observe, sample
from test_v02_combat_matched import REFERENCE, SOUL, ExchangeBody, HistoryThenDefer


def measured_hit(appraisal, seq):
    context = appraisal.combat_context("7:1")
    before = observe(appraisal, seq)
    after = observe(appraisal, seq + 1)
    assert appraisal.note_combat_hit("7:1", context=context, before_frame=before,
                                     settled=after, issued_sequence=seq, observed_sequence=seq + 1)


def favorable_local():
    appraisal = SubjectAppraisal(lambda _, hint: hint)
    observe(appraisal, 1)
    assert not appraisal.reflex_counter_ready("7:1")
    measured_hit(appraisal, 2)
    assert appraisal.combat_signature("7:1")[:2] == ("FAVORABLE", 1)
    assert not appraisal.reflex_counter_ready("7:1")
    measured_hit(appraisal, 4)
    assert appraisal.combat_signature("7:1")[:2] == ("FAVORABLE", 1)
    assert appraisal.reflex_counter_ready("7:1")
    return appraisal


@pytest.mark.parametrize("case", ["verified_no_loss", "net_loss", "past_only", "expired",
                                  "other_body", "other_target", "equipment_change", "low_hp",
                                  "unknown_hp", "occluded"])
def test_normal_counter_requires_current_corroborated_local_exchange(case):
    if case == "past_only":
        appraisal = SubjectAppraisal(lambda _, hint: hint)
        appraisal.configure_combat(lambda *_: (.8, 0.))
        observe(appraisal, 1)
        assert appraisal.combat_signature("7:1")[:2] == ("FAVORABLE", 1)
        assert not appraisal.reflex_counter_ready("7:1")
        return
    appraisal = favorable_local()
    if case in ("verified_no_loss", "net_loss"):
        damage(appraisal, 6)
        assert appraisal.reflex_counter_ready("7:1")  # pending event has no invented HP
        observe(appraisal, 7, hp=20 if case == "verified_no_loss" else 19)
    elif case == "expired":
        f, facts = sample(6)
        appraisal.observe(replace(f, observed_at=7 * OBSERVED_HALF_LIFE_MS), facts)
    elif case == "other_body":
        observe(appraisal, 6, scope=("another", 2))
    elif case == "other_target":
        observe(appraisal, 6, birth=2)
    elif case == "equipment_change":
        observe(appraisal, 6, equipment=False)
    elif case == "low_hp":
        observe(appraisal, 6, hp=8)
    elif case == "unknown_hp":
        observe(appraisal, 6, hp=None)
    elif case == "occluded":
        observe(appraisal, 6, empty=True, complete=False)
    assert appraisal.reflex_counter_ready("7:1") is (case == "verified_no_loss")


class TwoMeasuredHits(HistoryThenDefer):
    """Use real L1/Execution/Action to establish two independent hit receipts."""
    def __init__(self):
        super().__init__()
        self.strikes_left = 1

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.full_prompts.append(data)
        self.prompts.append(data["options"])
        if self.strikes_left:
            hit = next((k for k, row in data["options"].items()
                        if row != "DEFER" and row["skill"]["operation"] == "ATTACK"), None)
            if hit is not None:
                self.strikes_left -= 1
                return hit
        return identifiers[-1]


class NormalCounterBody(ExchangeBody):
    """CPU WorldBody proves a current before sample before honoring the guard."""
    def __init__(self, case):
        super().__init__(health=20)
        self.case = case
        self.counter_requests = []
        self.counter_writes = []
        self.evade_requests = []
        self.counter_done = asyncio.Event()
        self.walk = replace(self.walk, retreat_clearance=True)

    async def operate_retreat(self, target, ref, guard):
        assert guard()
        self.evade_requests.append(target)
        # A positively unissued refusal: arbitration must not turn it into
        # a second response; physical MOVE proof is tested with CPU Native.
        return Receipt(ref, None, "STALE_TARGET")

    def confirmed_available(self, operation, self_id, session_id):
        return (self.identity == (self_id, session_id)
                and not self.physical_authority_held)

    async def operate_counterattack(self, target, ref, guard):
        self.counter_requests.append(target)
        try:
            if self.case == "changed_before_write":
                self.health -= 1
            if self.case == "stale_before_write":
                self.clock_offset += 1500
            before = self.publish(probe=f"{ref.request_id}:before")
            await asyncio.wait_for(self.session.perception.wait_through(before), 2)
            if not guard():
                return Receipt(ref, None, "STALE_TARGET")
            self.counter_writes.append(target)
            return await self.operate("ATTACK", target, ref)
        finally:
            self.counter_done.set()


@pytest.mark.parametrize("case", ["favorable", "one_hit", "changed_before_write", "stale_before_write",
                                  "unfavorable", "out_of_range", "wrong_generation", "hold"])
def test_normal_counter_runtime_genuine_measured_exchange(tmp_path, case):
    async def scenario():
        root = tmp_path / "self"
        create(root, SOUL, [], world="minecraft")
        body, model = NormalCounterBody(case), TwoMeasuredHits()
        stop, worker, session = await started(root, model, body, explore_regions=False)
        body.session = session
        try:
            await until(lambda: body.hit_count == 1 and not session.execution.runs)
            appraisal = session.execution.capability.exploration.appraisal
            assert not appraisal.reflex_counter_ready(REFERENCE)
            if case != "one_hit":
                # A positively new relative observation opens the same legal
                # attack for a fresh ordinary L1 choice.
                model.strikes_left = 1
                body.skeleton = replace(body.skeleton, relative_position=(1., 0., 0.))
                await session.perception.wait_through(body.publish())
                await until(lambda: body.hit_count == 2 and not session.execution.runs)
                assert appraisal.reflex_counter_ready(REFERENCE)
                assert appraisal.combat_signature(REFERENCE)[:2] == ("FAVORABLE", 1)
            else:
                assert appraisal.combat_signature(REFERENCE)[:2] == ("FAVORABLE", 1)
            if case == "unfavorable":
                body.physical_authority_held = True
                await session.perception.wait_through(body.publish())
                await body.damage(session, 4)
                assert appraisal.combat_signature(REFERENCE)[0] == "UNFAVORABLE"
                body.physical_authority_held = False
                await session.perception.wait_through(body.publish())
            if case == "out_of_range":
                body.reach = False
                await session.perception.wait_through(body.publish())
            if case == "wrong_generation":
                body.skeleton = replace(body.skeleton, born_seq=body.sequence+1)
                await session.perception.wait_through(body.publish())
            if case == "hold":
                body.physical_authority_held = True
                await session.perception.wait_through(body.publish())
            trained = body.hit_count
            # A real accepted source-bound occurrence with no net loss yet:
            # the scripted before-probe may show changed health and veto.
            # The fixture queue is a single writer; don't publish an unrelated
            # sample concurrently with its own correlated before-probe.
            body.sequence += 1
            stimulus = body.sequence
            body.frames.put_nowait(Frame(
                *body.identity, stimulus, 250 * stimulus + body.clock_offset, (),
                damage=DamageEvent(body.skeleton.entity_id, body.skeleton.born_seq),
            ))
            await session.perception.wait_through(stimulus)
            if case in ("favorable", "changed_before_write", "stale_before_write"):
                await asyncio.wait_for(body.counter_done.wait(), 2)
                await until(lambda: session.reflex.running is None)
                assert body.counter_requests == [REFERENCE]
                assert body.counter_writes == ([REFERENCE] if case == "favorable" else [])
                assert body.hit_count == trained + (case == "favorable")
                assert len([r for r in events(session, "RUN_ENDED")
                            if r.get("identifier") == "REFLEX" and r.get("operation") == "ATTACK"]) == 1
                assert not body.evade_requests
            else:
                await asyncio.sleep(.05)
                await session.perception.wait_through(body.publish())
                assert not body.counter_requests and not body.counter_writes
                assert body.hit_count == trained
                assert len(body.evade_requests) == (case != "hold")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
