"""Opportunity recovery is based on current related evidence, not waiting time."""
import asyncio
from dataclasses import replace

from relay_v02.look import LOOK_REASON, LookView, look_targets
from relay_v02.perception import State
from relay_v02.plugins import ObservedReceipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Trace
from test_v02_gap_requalification_v32 import capability, feed, four, offers, sampled
from test_v02_move_intent_cognition import frame
from test_v02_move_intent_freshness_runtime import UnknownRoutes


def test_new_material_premise_reopens_only_its_sampled_direction():
    p, cap, ctx = capability(True)
    feed(p, cap, four(1, 1000))
    sampled(p, cap)
    # Positive acquisition of an unresolved read spends its current binding.
    for c in offers(cap):
        assert cap.admit_move_intent(c)
    assert not ctx.presentable()
    choices, opened = ctx.observe_body_opportunities(ctx.decision_choices, refresh=True)
    assert opened and {c.skill.operation for c in choices} == {"LOOK"}
    first_choices = ctx.decision_choices(choices)
    sampled(p, cap)
    for i in range(2, 247):
        feed(p, cap, four(i, 1000 + 500 * i))
        observed = ctx.observe_body_opportunities(ctx.decision_choices)
        assert not observed or not observed[0]
    assert not cap.look_options() and not ctx.presentable()
    row = four(247, 124500)
    first, *rest = row.move_intent_directions
    feed(p, cap, replace(row, move_intent_directions=(replace(first, evidence_key="d"*64), *rest)))
    c, = offers(cap)
    assert cap.admit_move_intent(c)
    new, opened = ctx.observe_body_opportunities(ctx.decision_choices, refresh=True)
    assert opened and len(new) == 1
    assert new[0].look_direction == first.control
    assert ctx.decision_choices(new)[0] not in first_choices
    assert p.body_frame.walk is None
    sampled(p, cap)
    assert not ctx.observe_body_opportunities(ctx.decision_choices, refresh=True)[0]
    assert set(cap.exploration._look_sampled) == set(look_targets(p))


class DirectionalUnknown(UnknownRoutes):
    def __init__(self):
        super().__init__("TERRAIN_UNKNOWN", 4)
        self.handlers["LOOK"] = None
        self.look = LookView("minecraft:overworld", 1, 0., (.5,64.,.5), directional=True)

    def publish(self, *, probe=None, look=None):
        self.sequence += 1
        row = frame(self.sequence)
        self.frames.put_nowait(replace(row, self_id=self.identity[0], session_id=self.identity[1],
            observed_at=self.at, native_probe=probe, look_focus=look or self.look,
            move_intent_directions=self.directions,
            percepts=row.percepts + (State("BodyHealth", 20), State("BodyHunger", 20),
                                     State("Resting", 0), State("Sleeping", 0))))
        return self.sequence

    async def operate(self, operation, target, ref):
        assert operation == "LOOK"  # No physical movement authority.
        self.operations.append((operation, target))
        before = self.publish(probe=f"{ref.request_id}:before")
        self.sequence += 1
        ack = self.sequence
        after = self.publish(probe=f"{ref.request_id}:after:0",
            look=replace(self.look, direction=self.look.direction_for(target),
                         witness=f"{ref.request_id}:before"))
        return ObservedReceipt(ref, after, LOOK_REASON, operation, target,
                               self.native_session, before, ack, None, "SUCCESS")


def test_runtime_directional_reobservation_is_bounded_and_event_driven(tmp_path):
    class ReadAndLook(Trace):
        async def select(self, prompt, identifiers):
            # Ordinary L1 chooses one presently offered action; never invents.
            import json
            options = json.loads(prompt)["options"]
            self.prompts.append(options)
            for op in ("LOOK", "MOVE"):
                for k, choice in options.items():
                    if choice != "DEFER" and choice["skill"]["operation"] == op:
                        return k
            return identifiers[-1]

    async def scenario():
        body, model = DirectionalUnknown(), ReadAndLook()
        root = tmp_path / "self"
        create(root, "まだ見ていない場所を知りたい。", [])
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(body.reads) == 4 and len(body.operations) == 8
                        and len(events(session, "RUN_ENDED")) >= 12)
            assert len({t for _, t in body.operations}) == 4
            before = len(model.prompts)
            for i in range(246):
                body.at += 500
                await session.perception.wait_through(body.publish())
            await asyncio.sleep(.02)
            assert len(model.prompts) == before and len(body.operations) == 8
            changed = body.directions[1]
            body.directions = (body.directions[0], replace(changed, evidence_key="f"*64), *body.directions[2:])
            await session.perception.wait_through(body.publish())
            await until(lambda: len(body.reads) == 5 and len(body.operations) == 9
                        and len(events(session, "RUN_ENDED")) >= 14)
            assert body.operations[-1] == ("LOOK", body.look.target_for(changed.control))
            assert all(op == "LOOK" for op, _ in body.operations)
            assert session.perception.body_frame.walk is None
            assert all(r["outcome"] is None for r in events(session, "RUN_ENDED")
                       if r["skill_id"] == "MOVE")
            for i in range(246):
                body.at += 500
                await session.perception.wait_through(body.publish())
            await asyncio.sleep(.02)
            assert len(body.reads) == 5 and len(body.operations) == 9
        except TimeoutError:
            print("recovery diagnostic", body.reads, body.operations,
                  [(r["skill_id"],r["target"],r["reason"]) for r in events(session,"RUN_ENDED")],
                  session.execution.capability.look_options(),
                  len(model.prompts))
            raise
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
