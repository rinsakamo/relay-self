"""One admitted SLEEP through the existing native effect owner."""

import asyncio

from relay_v02.persistence import joined_io
from relay_v02.plugins import ObservedReceipt
from relay_v02.sleep import bed_target

from .v02_effects import StaleTarget
from .v02_move import (
    CancelledBeforeDispatch,
    MoveHold,
    NativeNotApplied,
    PreflightReadTimeout,
    StaleBeforeDispatch,
    StoppedBeforeDispatch,
    _ack,
    _id,
    _probe,
    definitely_not_applied,
    discard_before_dispatch,
    dispatch_phase,
    reserve_before_dispatch,
    settle_confirmed,
)

# These durations belong to the bounded body action, never to cognition.
_ENTER_TIMEOUT = 2.0
_REST_TIMEOUT = 5.5
_WAKE_TIMEOUT = 1.1
_SAMPLE_DELAY = 0.12


def available_bed(row, target):
    if row is None or row.sleep is None:
        return None
    view = row.sleep
    if view.bed is not None and view.safe and view.sleeping is not True:
        if bed_target(view.bed) == target:
            return view.bed
    return None


def _view_at(row, actor):
    if row.snapshot.actor != actor or row.sleep is None:
        raise MoveHold("sleep observation crossed an unchecked body")
    return row.sleep


def _settle(journal, ref, target, before, entry, entry_index, start, stop, final, final_index):
    native = before.session_id
    _probe(before, native, _id(ref, "before"), -1)
    _ack(start, native, _id(ref, "sleep_at_bed"), "sleep_at_bed", before.seq)
    _probe(entry, native, _id(ref, f"sleep:{entry_index}"), start.seq)
    seq = entry.seq
    acks = (start,)
    if stop is not None:
        _ack(stop, native, _id(ref, "wake_self"), "wake_self", seq)
        seq = stop.seq
        acks += (stop,)
    _probe(final, native, _id(ref, f"sleep_end:{final_index}"), seq)
    actor = before.snapshot.actor
    bed = available_bed(before, target)
    entered, ended = _view_at(entry, actor), _view_at(final, actor)
    if (
        actor is None or bed is None or entered.sleeping is not True or entered.at != bed
        or ended.sleeping is not False
    ):
        raise MoveHold("missing independent sleep/wake evidence")
    journal._complete_effect(
        ref, "SLEEP", target, before, final, acks,
        dict(bed=bed, sleeping=entry.seq, sleeping_id=entry.request_id, actor=actor.entity_id),
    )


async def perform_sleep(channel, journal, ref, target, valid, stopping):
    epoch, child = channel.epoch, channel.child
    try:
        before = await channel.probe(epoch, _id(ref, "before"))
    except asyncio.CancelledError:
        raise CancelledBeforeDispatch
    except TimeoutError as error:
        raise PreflightReadTimeout(_id(ref, "before")) from error
    cell = available_bed(before, target)
    if cell is None or not valid(before):
        raise StaleTarget
    actor = before.snapshot.actor
    dispatch_phase(ref, "SLEEP", "RESERVING", observed=before.seq)
    await reserve_before_dispatch(joined_io, journal.prepare_effect, journal.discard_unissued_effect,
                                  ref, "SLEEP", target, before)
    dispatch_phase(ref, "SLEEP", "RESERVED", observed=before.seq)

    async def unissued(error):
        dispatch_phase(ref, "SLEEP", error.stage)
        await discard_before_dispatch(joined_io, journal.discard_unissued_effect,
                                      ref, "SLEEP", target, before)
        raise error

    if stopping():
        await unissued(StoppedBeforeDispatch())
    if not valid(channel.latest) or available_bed(channel.latest, target) != cell:
        await unissued(StaleBeforeDispatch("bed changed after reservation"))
    if not channel.live or channel.epoch != epoch or channel._waiting is not None:
        await unissued(StaleBeforeDispatch("native owner unavailable before sleep"))
    key = _id(ref, "sleep_at_bed")
    sent_after = channel.sequence
    async def release(row):
        view = _view_at(row, actor)
        if view.sleeping is not True or view.at != cell:
            raise MoveHold("wake requires the matching observed sleeping body")
        key = _id(ref, "wake_self")
        seq = channel.sequence
        dispatch_phase(ref, "SLEEP", "WAKE_CALLBACK", action_id=key)
        receipt = await channel.exchange(
            epoch, key, "wake_self", child.send_wake_self,
            witness=row.request_id,
        )
        dispatch_phase(ref, "SLEEP", "WAKE_REPLY", action_id=key, seq=receipt.seq, result=receipt.result,
                       certainty=receipt.dispatch)
        _ack(receipt, channel.session, key, "wake_self", seq)
        return receipt

    entry = None
    releasing = False
    try:
        dispatch_phase(ref, "SLEEP", "EFFECT_CALLBACK", effect="sleep_at_bed", action_id=key)
        start = await channel.exchange(
            epoch, key, "sleep_at_bed", child.send_sleep_at_bed,
            witness=before.request_id, bed=cell,
        )
        dispatch_phase(ref, "SLEEP", "EFFECT_REPLY", effect="sleep_at_bed", action_id=key, seq=start.seq,
                       result=start.result, certainty=start.dispatch)
        if definitely_not_applied(start, channel.session, key, "sleep_at_bed", sent_after):
            await unissued(NativeNotApplied("native sleep refused before mutation"))
        _ack(start, channel.session, key, "sleep_at_bed", sent_after)
        async with asyncio.timeout(_ENTER_TIMEOUT):
            for i in range(24):
                row = await channel.probe(epoch, _id(ref, f"sleep:{i}"))
                view = _view_at(row, actor)
                if view.sleeping is True:
                    if view.at != cell:
                        raise MoveHold("different bed was observed")
                    entry, entry_index = row, i
                    break
                if not view.safe or stopping() or row.snapshot.health < before.snapshot.health:
                    raise MoveHold("danger before sleep was confirmed")
                await asyncio.sleep(_SAMPLE_DELAY)
        if entry is None:
            raise MoveHold("entry not observed")

        deadline = asyncio.get_running_loop().time() + _REST_TIMEOUT
        stop = None
        i, unreadable_since = 0, None
        row = entry
        while True:
            view = _view_at(row, actor)
            if view.sleeping is False:
                break
            if view.sleeping is None:
                # Pose and bed position can update in separate packets. A
                # momentarily unqualified state proves neither sleep nor wake.
                now = asyncio.get_running_loop().time()
                unreadable_since = now if unreadable_since is None else unreadable_since
                if now - unreadable_since > 0.36 or not view.safe or stopping() or now >= deadline:
                    raise MoveHold("sleep evidence was lost")
                await asyncio.sleep(_SAMPLE_DELAY)
                row = await channel.probe(epoch, _id(ref, f"sleep_end:{i}"))
                i += 1
                continue
            unreadable_since = None
            if view.at != cell:
                raise MoveHold("sleep evidence changed bed")
            if not view.safe or stopping() or row.snapshot.health < before.snapshot.health or (
                asyncio.get_running_loop().time() >= deadline
            ):
                releasing = True
                async with asyncio.timeout(_WAKE_TIMEOUT):
                    stop = await release(row)
                    while True:
                        row = await channel.probe(epoch, _id(ref, f"sleep_end:{i}"))
                        i += 1
                        view = _view_at(row, actor)
                        if view.sleeping is False:
                            break
                        if view.sleeping is True and view.at != cell:
                            raise MoveHold("wake evidence changed bed")
                        await asyncio.sleep(_SAMPLE_DELAY)
                break
            await asyncio.sleep(_SAMPLE_DELAY)
            row = await channel.probe(epoch, _id(ref, f"sleep_end:{i}"))
            i += 1
        cancelled = await settle_confirmed(
            joined_io,
            lambda: journal.confirmed_effect(ref, "SLEEP", target, before),
            _settle, journal, ref, target, before, entry, entry_index, start, stop, row, i - 1
        )
        dispatch_phase(ref, "SLEEP", "SETTLED", seq=row.seq, cancelled=cancelled)
        return ObservedReceipt(
            ref, row.seq, "OBSERVED_SLEEP", "SLEEP", target,
            channel.session, before.seq, start.seq, stop.seq if stop else None,
            "SUCCESS", observed_effect_sequence=entry.seq,
        )
    except CancelledBeforeDispatch:
        raise
    except asyncio.CancelledError:
        # Best-effort release only on a separately fresh, positively observed
        # current sleeper. A cancelled Run does NOT clear the unresolved WAL.
        if not releasing and channel.live and channel.epoch == epoch:
            try:
                async with asyncio.timeout(0.6):
                    row = await channel.probe(epoch, _id(ref, "sleep_cancel"))
                    view = _view_at(row, actor)
                    if view.sleeping is True and view.at == cell:
                        await release(row)
            except Exception:
                channel.invalidate()
        raise
