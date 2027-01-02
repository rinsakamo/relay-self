"""Closed Studio's one-event autonomous speaking opportunity.

This is a Body observation (audience and open floor), neither a fabricated
viewer nor an instruction to speak. L1 may spend it silently. A caller must
explicitly report a new open floor from the closed studio; no scheduler.
"""
from dataclasses import replace
from time import time_ns

from .broadcast import MockBroadcastWorld
from .chat import SpeakingOpportunity
from .perception import Frame


def open_floor(world, *, session_id=None):
    world._require_session(session_id)
    if (not world.accepting or world._queue or world._floor is not None
            or not world.registry._viewers or world.frames.full()):
        raise ValueError("no current private audience floor")
    # The sequence is the current Body event, not a fictitious speech event.
    sequence = world._sequence + 1
    opening = SpeakingOpportunity(sequence, world.route)
    world.frames.put_nowait(Frame(*world.identity, sequence, time_ns() // 1_000_000,
                                 (), speaking_opportunity=opening))
    world._sequence = sequence
    world._floor = opening
    world._inputs[sequence] = opening
    return sequence


def matches_floor(world, binding):
    return (world.connected and world._floor is not None and world.identity is not None
            and binding.session_id == world.identity[1] and binding.speech == world._floor
            and world._inputs.get(world._floor.sequence) == world._floor)


def retire_floor(world, *, advance=True):
    if world._floor is None:
        return False
    world._cancel_offer()
    world._inputs.pop(world._floor.sequence, None)
    world._floor = None
    if advance:
        world._activate_head()
    return True


async def send_floor(world, binding, text, ref, **kwargs):
    """Use ordinary Body output authority; no viewer response correlation."""
    expression = kwargs.get("expression")
    receipt = await MockBroadcastWorld.send_chat(world, binding, text, ref)
    if receipt.status == "SENT":
        world._outputs[ref.request_id] = replace(world._outputs[ref.request_id], response_to=None, expression=expression)
        retire_floor(world)
    return receipt
