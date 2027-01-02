"""CPU-only matched comparison prompts from ordinary Runtime, no real model.

Only a scripted *history* establishes an observed exchange. The subsequent
selection is DEFER in every case; independent L1 proxies may evaluate the
printed synthetic prompts. Physical skill eligibility must be the same.
"""
import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.decision import COMBAT_GOAL, THREAT_GOAL
from relay_v02.equipment import EquipmentView
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import DamageEvent, Frame, State
from relay_v02.plugins import ObservedReceipt, Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_choice_restoration import ignoring_defer_for_qualification
from test_v02_shared_appraisal_runtime import AppraisalBody, FullTrace

SOUL = "状況を評価して生き延びたい。必要なら戦うが、無益な危険を冒したくない。"
REFERENCE = "17:1"


class ExchangeBody(AppraisalBody):
    """Visible same-incarnation target, physical hit and retreat both offered."""

    def __init__(self, *, health=8, hint=True, held=False, reach=True):
        super().__init__(kind="skeleton", hint=hint)
        self.skeleton = replace(self.skeleton, relative_position=(2., 0., 0.))
        self.health = health
        self.hunger = 20
        self.armor = (0, 0, 0, 0)
        self.epoch = 1
        self.clock_offset = 0
        self.physical_authority_held = held
        self.reach = reach
        self.hit_count = 0
        self.session = None

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        f = self.frames.get_nowait()
        rows = f.nearby_subjects
        self.frames.put_nowait(replace(
            f,
            observed_at=250 * seq + self.clock_offset,
            percepts=f.percepts + (State("BodyInWater", 0), State("BodySubmerged", 0)),
            equipment=EquipmentView(self.armor + (0,) * 36),
            subject_scope=("minecraft:overworld", self.epoch),
            observed_objects=ObservedObjects("minecraft:overworld", self.epoch, (ObservedBlock(1, 63, 0, "stone"),), ()),
            attack_offers=((self.skeleton.kind, f"{self.skeleton.entity_id}:{self.skeleton.born_seq}"),)
            if self.reach and rows else (),
        ))
        return seq

    async def damage(self, session, loss, *, bound=True, duplicate=False):
        # An event and its independent next body measurement establish a
        # local HP loss. Two unresolved events cannot allocate one net loss.
        self.sequence += 1
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, 250 * self.sequence + self.clock_offset, (),
            damage=DamageEvent(self.skeleton.entity_id, self.skeleton.born_seq) if bound else DamageEvent(),
        ))
        await asyncio.wait_for(session.perception.wait_through(self.sequence), 2)
        if duplicate:
            self.sequence += 1
            self.frames.put_nowait(Frame(
                *self.identity, self.sequence, 250 * self.sequence + self.clock_offset, (),
                damage=DamageEvent(self.skeleton.entity_id, self.skeleton.born_seq),
            ))
            await asyncio.wait_for(session.perception.wait_through(self.sequence), 2)
        self.health -= loss
        await asyncio.wait_for(session.perception.wait_through(self.publish()), 2)

    async def operate(self, operation, target, ref):
        self.operations.append((operation, target))
        if self.physical_authority_held:
            return Receipt(ref, None, "HOLD")
        assert operation == "ATTACK" and target == REFERENCE
        while self.session is None:
            await asyncio.sleep(0)
        before = self.publish(probe=f"{ref.request_id}:before")
        await asyncio.wait_for(self.session.perception.wait_through(before), 2)
        self.sequence += 1
        ack = self.sequence
        after = self.publish(probe=f"{ref.request_id}:after")
        self.hit_count += 1
        return ObservedReceipt(
            ref, after, "OBSERVED_HIT", operation, target, self.native_session,
            before, ack, None, "SUCCESS",
        )


class HistoryThenDefer(FullTrace):
    """Establish exactly one successful observed hit, if requested, then DEFER."""

    def __init__(self, strike=False):
        super().__init__()
        self.strike = strike

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        assert tuple(data["options"]) == identifiers
        self.full_prompts.append(data)
        self.prompts.append(data["options"])
        if self.strike:
            self.strike = False
            return next(k for k, row in data["options"].items()
                        if row != "DEFER" and row["skill"]["operation"] == "ATTACK")
        return identifiers[-1]


def defense_menu(prompt):
    return {
        (r["skill"]["operation"], r["skill"]["target"], r.get("action_motive"))
        for r in prompt["options"].values()
        if r != "DEFER" and r["goal_id"] in (THREAT_GOAL, COMBAT_GOAL)
    }


def actual_prompt(session):
    # Also capture ordinary Context's current matching view even where no
    # observation opportunity is intentionally raised after a static DEFER.
    context = session.execution.cognition.context
    with ignoring_defer_for_qualification(context):
        compiled = context.compile(session.execution.cognition.select_input_limit())
    assert compiled
    prompt, _, _ = compiled
    return json.loads(prompt)


HISTORIES = (
    "unknown", "harm", "ambiguous", "hit", "equipment", "new_incarnation", "decayed",
    "full_health", "self_moving", "other_closing", "unknown16", "harm16", "hit16",
)


def run_comparison(tmp_path, history, *, require_combat=True):
    async def scenario():
        root = tmp_path / "self"
        create(root, SOUL, [], world="minecraft")
        loss = history in {"harm", "harm16", "ambiguous", "equipment", "new_incarnation", "decayed"}
        health = (20 if history in {"full_health", "harm16"} else 16 if history in {"unknown16", "hit16"}
                  else 12 if loss else 8)
        body = ExchangeBody(health=health)
        if history in {"self_moving", "other_closing"}:
            body.skeleton = replace(body.skeleton, relative_position=(3., 0., 0.))
        model = HistoryThenDefer(strike=history in {"hit", "hit16"})
        stop, worker, session = await started(root, model, body, explore_regions=False)
        body.session = session
        try:
            await until(lambda: bool(model.full_prompts))
            if history in {"hit", "hit16"}:
                await until(lambda: body.hit_count == 1 and not session.execution.runs)
                assert [r["reason"] for r in events(session, "RUN_ENDED")] == ["OBSERVED_HIT"]
            if loss:
                await body.damage(session, 4, duplicate=history == "ambiguous")
            if history == "equipment":
                body.armor = (1, 0, 0, 0)
                await asyncio.wait_for(session.perception.wait_through(body.publish()), 2)
            if history == "new_incarnation":
                memory = session.execution.capability.memory
                prefix = memory.checkpoint_prefix()
                await asyncio.wait_for(memory.wait_checkpoint_prefix(prefix), 2)
                body.skeleton = replace(body.skeleton, born_seq=body.sequence + 1)
                await asyncio.wait_for(session.perception.wait_through(body.publish()), 2)
            if history in {"self_moving", "other_closing"}:
                if history == "self_moving":
                    body.origin = (1., 64., 0.)  # relative displacement, not max speed
                    body.walk = replace(body.walk, origin_xz=(1., 0.))
                body.skeleton = replace(body.skeleton, relative_position=(2., 0., 0.))
                await asyncio.wait_for(session.perception.wait_through(body.publish()), 2)
            if history == "decayed":
                body.clock_offset += 60_000 * 12
                await asyncio.wait_for(session.perception.wait_through(body.publish()), 2)
            await asyncio.sleep(.025)
            cap = session.execution.capability
            row, = cap.exploration.appraisal.view()
            assert row["current_hp"] == (20 if history == "full_health" else 16 if history.endswith("16") else 8)
            expected = {("ATTACK", f"17:{body.skeleton.born_seq}", None)}
            prompt = actual_prompt(session)
            # Context repeat policy may suppress the already-observed *hit*
            # option in the same current context, so inspect Capability also.
            offered = tuple(c for c in cap.candidates(goal_limit=None)
                            if c.goal_id in (THREAT_GOAL, COMBAT_GOAL))
            assert {c.skill.operation for c in offered} == {"MOVE", "ATTACK"}
            assert all(c.skill.operation != "ATTACK" or c.skill.target == f"17:{body.skeleton.born_seq}"
                       for c in offered)
            assert expected <= defense_menu(prompt)
            assert any(op == "MOVE" and motive == "RETREAT"
                       for op, _, motive in defense_menu(prompt))
            assert "DEFER" in prompt["options"].values()
            assert body.operations == ([("ATTACK", REFERENCE)] if history in {"hit", "hit16"} else [])
            print("COMBAT_MATCHED", history, json.dumps(prompt, ensure_ascii=False),
                  "APPRAISAL", json.dumps(row, ensure_ascii=False))
            if require_combat:
                projection = next(r for r in prompt["subject_appraisal"] if r["subject"] == row["subject"])
                assert (projection["combat"], projection["combat_confidence"]) == (row["combat"], row["combat_confidence"])
                expected_judgement = {
                    "harm": ("UNFAVORABLE", 2), "hit": ("FAVORABLE", 1),
                    "harm16": ("UNFAVORABLE", 2), "hit16": ("FAVORABLE", 1),
                    # Generalization across new local birth is weak; it must never
                    # retain the old individual’s full certainty or physical grant.
                    "new_incarnation": ("UNFAVORABLE", 1),
                }.get(history, ("UNKNOWN", 0))
                assert (row["combat"], row["combat_confidence"]) == expected_judgement
                if history == "new_incarnation":
                    assert row["combat_basis"] == "PAST_COMPARABLE_EXCHANGE_CURRENT_UNVERIFIED"
                if history == "decayed":
                    assert row["combat_confidence"] == 0
                    assert "observed_net_hp_loss" not in row
                if history in {"self_moving", "other_closing"}:
                    assert row["motion_basis"] == "OBSERVED_DISPLACEMENT"
                    assert row["motion"] == ("LOWER" if history == "self_moving" else "HIGHER")
            return prompt
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    return asyncio.run(scenario())


@pytest.mark.parametrize("history", HISTORIES)
def test_matched_combat_prompt_keeps_ordinary_defense_choices(tmp_path, history):
    run_comparison(tmp_path, history)


def test_same_combat_evidence_after_defer_does_not_reopen_or_override_hold(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, SOUL, [], world="minecraft")
        body, model = ExchangeBody(health=12), HistoryThenDefer()
        stop, worker, session = await started(root, model, body, explore_regions=False)
        body.session = session
        try:
            await until(lambda: session.execution.defers >= 1)
            count = len(model.full_prompts)
            await body.damage(session, 4)
            await until(lambda: len(model.full_prompts) > count and session.execution.defers >= 2)
            await asyncio.sleep(.025)
            count = len(model.full_prompts)
            # Below the new 7.5s temporary DEFER preference boundary.
            for _ in range(20):
                await asyncio.wait_for(session.perception.wait_through(body.publish()), 2)
            await asyncio.sleep(.025)
            assert len(model.full_prompts) == count
            assert not body.operations

            body.physical_authority_held = True
            await asyncio.wait_for(session.perception.wait_through(body.publish()), 2)
            await body.damage(session, 2)
            assert session.execution.capability.exploration.appraisal.view()[0]["combat"] == "UNFAVORABLE"
            assert not any(c.skill.operation in {"ATTACK", "MOVE"}
                           for c in session.execution.cognition.context.presentable())
            assert not body.operations
            body.physical_authority_held = False
            count = len(model.full_prompts)
            await asyncio.wait_for(session.perception.wait_through(body.publish()), 2)
            await until(lambda: len(model.full_prompts) > count)
            assert {r["skill"]["operation"] for r in model.full_prompts[-1]["options"].values()
                    if r != "DEFER"} == {"ATTACK", "MOVE"}
            assert not body.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
