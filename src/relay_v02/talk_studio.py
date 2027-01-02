"""Opt-in E9 Studio Body: current bounded input offers and one episode owner."""
import asyncio
from dataclasses import dataclass, replace
from time import monotonic, time_ns

from .broadcast import MockBroadcastOutput, MockBroadcastWorld
from .channels import ActorRef
from .chat import SpeakingOpportunity, Speech, valid_text
from .perception import Frame, State
from .plugins import ChatReceipt
from .state import valid_id
from .studio_audio import EVENT_TTL, PhoneAudioEvent, supported_text, valid_epoch
from .studio_body import MAX_EVENTS, MAX_SESSION_COMMENTS, StudioWorld
from .talk import MAX_SEGMENTS, Audience, Topic


def _valid_ref(value):
    try:
        return valid_id(value)
    except (ValueError, TypeError):
        return False


@dataclass
class _Episode:
    binding: object
    ref: object
    entry: object
    deadline: float
    ordinal: int = 1


class TalkStudioWorld(StudioWorld):
    """Existing Studio transport and privacy; TALK only when configured.

    Current candidates are not delivery authority. begin_talk consumes exactly
    one offered source and binds the selected audience/route to a parent Run.
    All later delivery uses distinct request IDs and increasing ordinals.
    """
    talk_enabled = True
    cross_channel = False
    chat_visibility = "PRIVATE"
    serialized_operations = frozenset({"CHAT"})

    def __init__(self, *args, max_segments=3, episode_seconds=120, **kwargs):
        super().__init__(*args, **kwargs)
        if type(max_segments) is not int or not 1 <= max_segments <= MAX_SEGMENTS:
            raise ValueError("invalid TALK segment budget")
        if type(episode_seconds) not in (int, float) or not 1 <= episode_seconds <= 180:
            raise ValueError("invalid TALK episode duration")
        self.talk_max_segments = max_segments
        self._episode_seconds = episode_seconds
        self._timers = {}
        self._episode = None
        self._deferred_floor = set()
        self._activation = None
        self._parent_runs = set()

    async def connect(self, self_id, session_id):
        ops = await super().connect(self_id, session_id)
        self._episode = None
        self._deferred_floor.clear()
        self._parent_runs.clear()
        return ops

    def _activate_head(self):
        # Coalesce accepted comments already waiting in the same scheduling turn.
        # No timer or semantic selection: one bounded batch of actual inputs.
        if self.accepting and self.connected and self._activation is None and not self.frames.full():
            self._activation = asyncio.get_running_loop().call_soon(self._offer_pending)

    def _offer_pending(self):
        self._activation = None
        if not self.accepting or not self.connected or self.frames.full():
            return
        batch = []
        for entry in tuple(self._queue):
            if entry.sequence is not None:
                continue
            try:
                admitted = self.registry.lookup(entry.handle) == entry.viewer
            except ValueError:
                admitted = False
            if not admitted:
                self._finish(entry, "REVOKED", advance=False)
            elif entry.response_to is not None and entry.response_to not in self._outputs:
                self._finish(entry, "STALE_RESPONSE", advance=False)
            else:
                sequence = self._sequence + len(batch) + 1
                speaker = self.route + ":" + entry.viewer.actor
                speech = Speech(sequence, entry.text, speaker, self.route, entry.response_to,
                                entry.reaction, entry.viewer.display_name,
                                actor=ActorRef(self.route, entry.viewer.actor) if self.cross_channel else None)
                batch.append((entry, speech))
        if batch:
            sequence = batch[-1][1].sequence
            self.frames.put_nowait(Frame(*self.identity, sequence, time_ns() // 1_000_000,
                                         (), speech=tuple(speech for _, speech in batch)))
            self._sequence = sequence
            for entry, speech in batch:
                self._inputs[speech.sequence] = speech
                entry.sequence, entry.status = speech.sequence, "OFFERED"
                self._arm_offer(entry)

    async def observe(self):
        # A revoked/expired member of an actual batch does not erase peers'
        # independent observations. Freshness is per input source.
        while True:
            frame = await MockBroadcastWorld.observe(self)
            self._activate_head()
            if frame.speaking_opportunity is not None and frame.speaking_opportunity != self._floor:
                continue
            if frame.speech:
                live = tuple(speech for speech in frame.speech if self._inputs.get(speech.sequence) == speech)
                if not live:
                    continue
                frame = replace(frame, speech=live)
            return frame

    def _arm_offer(self, subject):
        seq = subject.sequence
        session = self.identity

        async def expire():
            try:
                await asyncio.sleep(self._offer_seconds)
                if self.accepting and self.identity == session:
                    if self._floor is subject:
                        self._retire_opening()
                    elif subject in self._queue:
                        self._finish(subject, "EXPIRED")
            except asyncio.CancelledError:
                pass

        task = asyncio.create_task(expire())
        self._timers[seq] = task
        self._offer_tasks.add(task)
        task.add_done_callback(self._offer_tasks.discard)

    def _cancel_timer(self, sequence):
        task = self._timers.pop(sequence, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def _finish(self, entry, status, *, advance=True):
        self._cancel_timer(entry.sequence)
        self._queue.remove(entry)
        entry.status = status
        self._inputs.pop(entry.sequence, None)
        if advance:
            self._activate_head()

    def _retire_opening(self):
        if self._floor is None:
            return
        sequence = self._floor.sequence
        self._cancel_timer(sequence)
        self._inputs.pop(sequence, None)
        self._floor = None
        self._deferred_floor.clear()

    def open_floor(self, *, session_id=None, audience_handles=(), topic=None, resume=None):
        """Body-observed current floor. Selected group handles are explicit owner evidence."""
        self._require_session(session_id)
        if (self._floor is not None or self.frames.full()
                or self._floor_count >= MAX_SESSION_COMMENTS):
            raise ValueError("no available current speaking floor")
        if (type(audience_handles) is not tuple or len(audience_handles) > 8
                or len(set(audience_handles)) != len(audience_handles)):
            raise ValueError("invalid observed floor group")
        viewers = tuple(self.registry.lookup(h) for h in audience_handles)
        if not viewers and len(self.registry._viewers) == 1:
            viewers = tuple(self.registry._viewers.values())
        audiences = [Audience("SELF")]
        if self.registry._viewers:
            audiences.append(Audience("ALL"))
        if viewers:
            actors = tuple(self.route + ":" + v.actor for v in viewers)
            names = tuple(v.display_name for v in viewers)
            audiences.append(Audience("INDIVIDUAL" if len(actors) == 1 else "GROUP", actors, names))
        if topic is None:
            topic = Topic("OPEN")
        elif type(topic) is not Topic or self._episode is not None:
            # Automatic new opening is never a simultaneous speech lease.
            raise ValueError("no available typed speaking floor")
        if resume is not None:
            # Keep the intent/audience, not the earlier delivery authority.
            # The currently authenticated members must still be admissible.
            if (resume.route != self.route or resume.topic != topic
                    or resume.channel is not None and (resume.channel.kind != "EXTERNAL"
                        or resume.channel.generation != self._speech_epoch
                        or resume.channel.visibility != self.chat_visibility)
                    or not self._current_audience(resume.audience)):
                raise ValueError("inactive previous Topic")
            if resume.audience.actors:
                by_actor = {self.route + ":" + v.actor: v.display_name for v in self.registry._viewers.values()}
                audiences = [Audience(resume.audience.kind, resume.audience.actors,
                                      tuple(by_actor[a] for a in resume.audience.actors))]
            elif resume.audience.kind in ("ALL", "SELF"):
                audiences = [Audience(resume.audience.kind)]
            else:
                raise ValueError("invalid previous audience")
        sequence = self._sequence + 1
        opening = SpeakingOpportunity(sequence, self.route, tuple(audiences), topic=topic)
        self.frames.put_nowait(Frame(*self.identity, sequence, time_ns() // 1_000_000,
                                     (), speaking_opportunity=opening))
        self._sequence = sequence
        self._floor_count += 1
        self._floor = opening
        self._inputs[sequence] = opening
        self._arm_offer(opening)
        return sequence

    def revoke_viewer(self, handle, *, session_id=None):
        self._require_session(session_id)
        if not self.registry.revoke(handle):
            return False
        for entry in tuple(self._queue):
            if entry.handle == handle:
                self._finish(entry, "REVOKED", advance=False)
        self._activate_head()
        return True

    def _current_audience(self, audience):
        if not self.accepting or not self.connected or not self.registry._available:
            return False
        actors = {self.route + ":" + v.actor for v in self.registry._viewers.values()}
        if audience.kind == "SELF":
            return True  # Owner presentation route; no invented listener.
        if audience.kind == "ALL":
            return bool(actors)
        return set(audience.actors) <= actors

    def talk_available(self, binding):
        if (binding.talk is None or not self.accepting or self.identity is None
                or binding.session_id != self.identity[1] or binding.talk.route != self.route
                or binding.channel is not None and (binding.channel.kind != "EXTERNAL"
                    or binding.channel.generation != self._speech_epoch or binding.channel.visibility != self.chat_visibility)
                or self._inputs.get(binding.speech.sequence) != binding.speech
                or not self._current_audience(binding.talk.audience)):
            return False
        if isinstance(binding.speech, SpeakingOpportunity):
            return (self._floor == binding.speech and binding.talk.audience not in self._deferred_floor
                    and binding.talk.audience in self._floor.audiences
                    and binding.talk.topic == self._floor.topic)
        return any(e.sequence == binding.speech.sequence for e in self._queue)

    def decline_chat(self, binding):
        if not self.talk_available(binding):
            return False
        if isinstance(binding.speech, SpeakingOpportunity):
            self._deferred_floor.add(binding.talk.audience)
            if not any(a not in self._deferred_floor and self._current_audience(a)
                       for a in self._floor.audiences):
                self._retire_opening()
        else:
            entry = next(e for e in self._queue if e.sequence == binding.speech.sequence)
            self._finish(entry, "DECLINED")
        return True

    def begin_talk(self, binding, ref):
        if (self._episode is not None or not self.talk_available(binding)
                or (ref.self_id, ref.session_id) != self.identity
                or not _valid_ref(ref.run_id) or not _valid_ref(ref.request_id)
                or ref.run_id in self._parent_runs or ref.request_id in self._requests):
            return False
        entry = None
        if isinstance(binding.speech, SpeakingOpportunity):
            self._retire_opening()
        else:
            entry = next(e for e in self._queue if e.sequence == binding.speech.sequence)
            self._finish(entry, "OFFERED")  # Source consumed once; SENT only on actual send.
        self._parent_runs.add(ref.run_id)
        self._requests.add(ref.request_id)
        self._episode = _Episode(binding, ref, entry, monotonic() + self._episode_seconds)
        return True

    def talk_current(self, binding, parent):
        ep = self._episode
        return (ep is not None and ep.binding == binding and ep.ref == parent
                and self.identity == (parent.self_id, parent.session_id)
                and self.connected and self.accepting
                and (binding.channel is None or binding.channel.generation == self._speech_epoch)
                and monotonic() < ep.deadline and self._current_audience(binding.talk.audience))

    def end_talk(self, binding, parent):
        ep = self._episode
        if ep is None or ep.binding != binding or ep.ref != parent:
            return False
        if ep.entry is not None and ep.entry.status == "OFFERED":
            ep.entry.status = "DECLINED"
        self._episode = None
        return True

    async def send_chat(self, binding, text, ref, *, expression=None):
        return ChatReceipt(ref, binding, "REJECTED")  # No old or competing write path.

    async def send_talk_segment(self, binding, text, ref, *, parent, ordinal, expression=None):
        ep = self._episode
        if (not self.talk_current(binding, parent) or ep is None
                or ref.self_id != parent.self_id or ref.session_id != parent.session_id
                or ref.run_id != parent.run_id or ref.request_id == parent.request_id
                or not _valid_ref(ref.request_id) or ref.request_id in self._requests
                or type(ordinal) is not int or ordinal != ep.ordinal or ordinal > self.talk_max_segments
                or not valid_text(text)
                or expression is not None and expression not in self.chat_expressions):
            return ChatReceipt(ref, binding, "REJECTED")
        self._requests.add(ref.request_id)
        ep.ordinal += 1
        seen = binding.speech.sequence if ep.entry is not None else None
        self._outputs[ref.request_id] = MockBroadcastOutput(ref, self.route, seen, text, expression)
        while len(self._outputs) > MAX_EVENTS:
            self._outputs.popitem(last=False)
        audience = binding.talk.audience
        actor = None
        if audience.kind == "INDIVIDUAL":
            actor = audience.actors[0].removeprefix(self.route + ":")
            self._output_actors[ref.request_id] = actor
            while len(self._output_actors) > MAX_EVENTS:
                self._output_actors.popitem(last=False)
        if ep.entry is not None:
            ep.entry.status = "SENT"
        self._record_speech(text, expression, actor=actor)
        return ChatReceipt(ref, binding, "SENT")

    def phone_audio_watermark(self, session_id, handle):
        """ON anchors to actual latest actor delivery, not only playable PCM."""
        try:
            self._require_session(session_id)
            viewer = self.registry.lookup(handle)
        except ValueError:
            return False, None, None
        if self._speech_epoch is None:
            return False, None, None
        latest = next((seq for seq, _, _, actor, _ in reversed(self._speech_events)
                       if actor == viewer.actor), None)
        return True, self._speech_epoch, latest

    def phone_audio_after(self, session_id, handle, epoch, after):
        """Earliest retained, authorized new segment following a phone cursor.

        Text/actor/epoch remain Body-owned. A missing/expired event is never
        reconstructed and no new event can turn old unauthorized text into PCM.
        """
        try:
            self._require_session(session_id)
            viewer = self.registry.lookup(handle)
        except ValueError:
            return False, None, None
        if not valid_epoch(epoch) or epoch != self._speech_epoch or type(after) is not int or not 0 <= after <= self._speech_head:
            return False, None, None
        for sequence, text, _, actor, at in self._speech_events:
            if (sequence > after and actor == viewer.actor
                    and monotonic() - at < EVENT_TTL and supported_text(text)):
                return True, epoch, PhoneAudioEvent(session_id, epoch, sequence, actor, text)
        return True, epoch, None

    def studio_status(self):
        return {**super().studio_status(), "automatic_talk": True}

    def _retire_episode(self, status):
        if self._activation is not None:
            self._activation.cancel()
            self._activation = None
        ep = self._episode
        if ep is not None and ep.entry is not None and ep.entry.status == "OFFERED":
            ep.entry.status = status
        self._episode = None

    def stop_studio(self, expected_session):
        if not self.connected or self.identity is None or expected_session != self.identity[1]:
            return False
        self._retire_episode("CLOSED")
        self._retire_opening()
        stopped = super().stop_studio(expected_session)
        if stopped and self.cross_channel:
            # Explicit owner stop retires the communication generation even
            # while the physical reader is still operating. Queued offers
            # have already lost authority; no stale replay.
            while not self.frames.empty():
                self.frames.get_nowait()
            self._publish(percepts=(State("InterfaceReady", 0),))
        return stopped

    async def close(self):
        self._retire_episode("CLOSED")
        self._retire_opening()
        for sequence in tuple(self._timers):
            self._cancel_timer(sequence)
        await super().close()
