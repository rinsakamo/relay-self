"""Private, owner-operated Studio audience on the ordinary text World Body.

No external account or viewer-provided actor IDs. A trusted local caller
allocates synthetic viewers and may reuse their registry on a new Body.
"""
import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from time import monotonic
from uuid import uuid4

from .autonomous_floor import matches_floor, open_floor, retire_floor, send_floor
from .broadcast import MockBroadcastWorld
from .chat import valid_text
from .plugins import ChatReceipt
from .relationship import REACTIONS
from .studio_audio import EVENT_TTL, PhoneAudioEvent, supported_text
from .studio_viewer_store import MAX_VIEWERS, StudioViewerStore, valid_display_name

MAX_PENDING = 32
MAX_EVENTS = 128
MAX_SESSION_COMMENTS = 4096
MAX_SPEECH_EVENTS = 32
STUDIO_EXPRESSIONS = ("neutral", "happy", "angry", "sad", "relaxed", "surprised")


@dataclass(frozen=True)
class _Viewer:
    actor: str
    display_name: str


class StudioViewerRegistry:
    """Owner-held viewer credentials scoped to exactly one Self and World.

    The optional private owner store retains server-issued identities. Names
    are never identity evidence, and in-process fixtures need no store.
    """

    def __init__(self, self_id, world_id, *, store=None):
        self.scope = self_id, world_id
        if store is not None and (type(store) is not StudioViewerStore or store.scope != self.scope):
            raise ValueError("private viewer store scope mismatch")
        self._store = store
        self._available = True
        self._viewers = {} if store is None else {
            handle: _Viewer(**row) for handle, row in store.load().items()
        }

    @staticmethod
    def _rows(viewers):
        return {handle: dict(actor=viewer.actor, display_name=viewer.display_name)
                for handle, viewer in viewers.items()}

    def _replace(self, updated):
        if not self._available:
            raise ValueError("private viewer authority unavailable")
        if self._store is not None:
            try:
                self._store.replace(self._rows(self._viewers), self._rows(updated))
            except (OSError, ValueError, RecursionError):
                # An uncertain disk commit is not proof of current authority.
                # Do not continue admitting/sending as any stale viewer.
                self._available = False
                self._viewers.clear()
                raise ValueError("private viewer authority unavailable") from None
        self._viewers = updated

    def admit(self, display_name):
        if not valid_display_name(display_name):
            raise ValueError("invalid display name")
        if len(self._viewers) >= MAX_VIEWERS:
            raise ValueError("private viewer limit")
        used = set(self._viewers) | {viewer.actor for viewer in self._viewers.values()}
        handle = uuid4().hex
        while handle in used:
            handle = uuid4().hex
        actor = uuid4().hex
        while actor == handle or actor in used:
            actor = uuid4().hex
        self._replace({**self._viewers, handle: _Viewer(actor, display_name)})
        return handle

    def lookup(self, handle):
        viewer = self._viewers.get(handle) if type(handle) is str else None
        if viewer is None:
            raise ValueError("unknown private viewer")
        return viewer

    def revoke(self, handle):
        if type(handle) is not str:
            return False
        if handle not in self._viewers:
            return False
        updated = dict(self._viewers)
        del updated[handle]
        self._replace(updated)
        return True


@dataclass
class _Comment:
    ticket: int
    handle: str
    viewer: _Viewer
    text: str
    response_to: str | None
    reaction: str | None
    sequence: int | None = None
    status: str = "QUEUED"


class StudioWorld(MockBroadcastWorld):
    """Bounded ordinary-reply queue for a private, authenticated owner UI.

    Only the head is perceived because the common Communication Schema has
    one current reply Goal. Each next comment is a new observed opportunity,
    not a forced reply. DEFER/no-dispatch failure retires that exact head.
    """

    route_prefix = "private-studio"
    chat_expressions = STUDIO_EXPRESSIONS
    autonomous_chat = True

    def __init__(self, world_id, disclosure, *, registry=None, offer_seconds=60):
        super().__init__(world_id, disclosure)
        if registry is None:
            registry = StudioViewerRegistry(disclosure.self_id, world_id)
        if (type(registry) is not StudioViewerRegistry
                or registry.scope != (disclosure.self_id, world_id)):
            raise ValueError("private viewer registry scope mismatch")
        self.registry = registry
        if type(offer_seconds) not in (int, float) or not 0 < offer_seconds <= 120:
            raise ValueError("invalid private Studio offer bound")
        self._offer_seconds = offer_seconds
        self._offer_timer = None
        self._offer_tasks = set()
        self._queue = deque()
        self._history = OrderedDict()
        self._output_actors = OrderedDict()
        self._ticket = 0
        self.accepting = False
        self._floor = None
        self._floor_count = 0
        self._speech_epoch = None
        self._speech_head = 0
        self._speech_events = deque(maxlen=MAX_SPEECH_EVENTS)

    async def connect(self, self_id, session_id):
        operations = await super().connect(self_id, session_id)
        self._queue.clear()
        self._history.clear()
        self._output_actors.clear()
        self._ticket = 0
        self._floor = None
        self._floor_count = 0
        self._speech_epoch = uuid4().hex
        self._speech_head = 0
        self._speech_events.clear()
        self.accepting = True
        return operations

    def _require_session(self, session_id):
        if not self.accepting or not self.connected or self.identity is None or (
            session_id is not None and session_id != self.identity[1]
        ):
            raise ValueError("stale private Studio session")

    def admit_viewer(self, display_name, *, session_id=None):
        self._require_session(session_id)
        return self.registry.admit(display_name)

    def revoke_viewer(self, handle, *, session_id=None):
        self._require_session(session_id)
        if not self.registry.revoke(handle):
            return False
        for entry in tuple(self._queue):
            if entry.handle == handle:
                self._finish(entry, "REVOKED", advance=False)
        if not self.registry._viewers:
            retire_floor(self, advance=False)
        self._activate_head()
        return True

    def open_floor(self, *, session_id=None):
        """Report a genuine open floor observed in this private synthetic Studio."""
        if self._floor_count >= MAX_SESSION_COMMENTS:
            raise ValueError("private Studio opening limit")
        sequence = open_floor(self, session_id=session_id)
        self._floor_count += 1
        self._arm_offer(self._floor)
        return sequence

    def comment(self, *args, **kwargs):
        raise ValueError("Studio comments require an admitted viewer handle")

    def submit_comment(self, handle, text, *, response_to=None, reaction=None, session_id=None):
        self._require_session(session_id)
        viewer = self.registry.lookup(handle)
        if not valid_text(text):
            raise ValueError("invalid private comment")
        if response_to is not None and (
            type(response_to) is not str or self._output_actors.get(response_to) != viewer.actor
            or response_to not in self._outputs
        ):
            raise ValueError("response must correlate to this viewer's current delivered output")
        if reaction is not None and (response_to is None or reaction not in REACTIONS):
            raise ValueError("invalid explicit reaction")
        if len(self._queue) >= MAX_PENDING:
            raise ValueError("private Studio queue full")
        if self._ticket >= MAX_SESSION_COMMENTS:
            raise ValueError("private Studio session comment limit")
        self._ticket += 1
        entry = _Comment(self._ticket, handle, viewer, text, response_to, reaction)
        self._queue.append(entry)
        self._history[entry.ticket] = entry
        self._activate_head()
        # At most MAX_PENDING live records, so terminal eviction never erases
        # an active head or any queued request.
        while len(self._history) > MAX_EVENTS:
            terminal = next(ticket for ticket, old in self._history.items() if old not in self._queue)
            del self._history[terminal]
        return entry.ticket

    def _activate_head(self):
        if not self.accepting or not self.connected or not self._queue or self.frames.full() or self._floor is not None:
            return
        entry = self._queue[0]
        if entry.sequence is not None:
            return
        try:
            same = self.registry.lookup(entry.handle) == entry.viewer
        except ValueError:
            same = False
        if not same:
            self._finish(entry, "REVOKED", advance=False)
            self._activate_head()
            return
        # Only one input is active, and no queue history leaks to cognition.
        # If a prior reply has been evicted by the same bounded Body, retire
        # the stale correlation instead of inventing a new social observation.
        if entry.response_to is not None and entry.response_to not in self._outputs:
            self._finish(entry, "STALE_RESPONSE", advance=False)
            self._activate_head()
            return
        entry.sequence = super().comment(entry.viewer.actor, entry.text,
                                         response_to=entry.response_to, reaction=entry.reaction)
        entry.status = "OFFERED"
        self._arm_offer(entry)

    async def observe(self):
        while True:
            frame = await super().observe()
            self._activate_head()
            # The frame may have waited in the Body during revocation/expiry.
            # Never offer an already retired comment or opening as a new event.
            if frame.speaking_opportunity is not None and frame.speaking_opportunity != self._floor:
                continue
            if any(self._inputs.get(speech.sequence) != speech for speech in frame.speech):
                continue
            return frame

    def _matching(self, binding):
        if (not self.accepting or not self.connected or not self._queue
                or binding.session_id != self.identity[1]):
            return None
        head = self._queue[0]
        if (head.sequence is None or self._inputs.get(head.sequence) != binding.speech
                or head.sequence != binding.speech.sequence):
            return None
        return head

    def _arm_offer(self, subject):
        # One current communication binding, one bounded Body-owned expiry.
        # This retires a no-progress offer only; never selects or speaks.
        self._cancel_offer()
        session = self.identity

        async def expire():
            try:
                await asyncio.sleep(self._offer_seconds)
                if not self.accepting or self.identity != session:
                    return
                if self._floor is subject:
                    retire_floor(self)
                elif self._queue and self._queue[0] is subject:
                    self._finish(subject, "EXPIRED")
            except asyncio.CancelledError:
                pass

        timer = asyncio.create_task(expire())
        self._offer_timer = timer
        self._offer_tasks.add(timer)
        timer.add_done_callback(self._offer_tasks.discard)

    def _cancel_offer(self):
        timer, self._offer_timer = self._offer_timer, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()

    def _finish(self, entry, status, *, advance=True):
        if self._queue and self._queue[0] is entry and entry.sequence is not None:
            self._cancel_offer()
        self._queue.remove(entry)
        entry.status = status
        if entry.sequence is not None:
            self._inputs.pop(entry.sequence, None)
        if advance:
            self._activate_head()

    def decline_chat(self, binding):
        if matches_floor(self, binding):
            return retire_floor(self)
        entry = self._matching(binding)
        if entry is None:
            return False
        self._finish(entry, "DECLINED")
        return True

    async def send_chat(self, binding, text, ref, *, expression=None):
        if matches_floor(self, binding):
            if (not self.accepting or not self.registry._viewers
                    or expression is not None and expression not in self.chat_expressions):
                return ChatReceipt(ref, binding, "REJECTED")
            receipt = await send_floor(self, binding, text, ref, expression=expression)
            if receipt.status == "SENT":
                self._record_speech(text, expression)
            return receipt
        entry = self._matching(binding)
        if entry is None or expression is not None and expression not in self.chat_expressions:
            return ChatReceipt(ref, binding, "REJECTED")
        try:
            admitted = self.registry.lookup(entry.handle) == entry.viewer
        except ValueError:
            admitted = False
        if not admitted:
            self._finish(entry, "REVOKED")
            return ChatReceipt(ref, binding, "REJECTED")
        receipt = await super().send_chat(binding, text, ref)
        if receipt.status == "SENT":
            self._outputs[ref.request_id] = replace(self._outputs[ref.request_id], expression=expression)
            self._output_actors[ref.request_id] = entry.viewer.actor
            while len(self._output_actors) > MAX_EVENTS:
                self._output_actors.popitem(last=False)
            self._finish(entry, "SENT")
            self._record_speech(text, expression, actor=entry.viewer.actor)
        return receipt

    def _record_speech(self, text, expression, *, actor=None):
        # Called exactly once by each successful SEND path, after ordinary
        # Body delivery admission. No prompt, decision, or acoustic evidence.
        if not self.connected or not self.accepting or self._speech_epoch is None:
            return
        self._speech_head += 1
        self._speech_events.append((self._speech_head, text, expression, actor, monotonic()))

    def _clear_speech(self):
        self._speech_epoch = None
        self._speech_head = 0
        self._speech_events.clear()

    def speech_events(self):
        """Bounded projection for the authenticated private presentation sink."""
        if not self.connected or not self.accepting or self._speech_epoch is None:
            return dict(active=False, epoch=None, head=0, events=[])
        return dict(active=True, epoch=self._speech_epoch, head=self._speech_head,
                    events=[dict(sequence=sequence, text=text, expression=expression)
                            for sequence, text, expression, _, _ in self._speech_events])

    def phone_audio(self, session_id, handle):
        """Most recent delivered reply of this exact admitted viewer only.

        The private phone does not receive a general renderer feed or any
        other viewer's event. Open-floor speech remains a PC presentation.
        """
        try:
            self._require_session(session_id)
            viewer = self.registry.lookup(handle)
        except ValueError:
            return False, None, None
        epoch = self._speech_epoch
        if not epoch:
            return False, None, None
        for sequence, text, _, actor, at in reversed(self._speech_events):
            if actor != viewer.actor:
                continue
            if monotonic() - at >= EVENT_TTL or not supported_text(text):
                break
            return True, epoch, PhoneAudioEvent(session_id, epoch, sequence, actor, text)
        return True, epoch, None

    def studio_status(self):
        """Bounded owner-only status; no Soul/Memory/context or viewer actor IDs."""
        return dict(
            connected=self.connected, accepting=self.accepting,
            floor_open=self._floor is not None,
            session_id=self.identity[1] if self.connected else None,
            viewers=[dict(handle=handle, display_name=viewer.display_name)
                     for handle, viewer in self.registry._viewers.items()],
            comments=[dict(sequence=entry.ticket, speech_sequence=entry.sequence,
                           display_name=entry.viewer.display_name, text=entry.text, status=entry.status)
                      for entry in self._history.values()],
            outputs=[dict(request_id=out.ref.request_id, response_to=out.response_to, text=out.text, expression=out.expression)
                     for out in self.sent],
        )

    def stop_studio(self, expected_session):
        if not self.connected or self.identity is None or expected_session != self.identity[1]:
            return False
        self.accepting = False
        self._clear_speech()
        retire_floor(self, advance=False)
        for entry in tuple(self._queue):
            self._finish(entry, "CLOSED", advance=False)
        return True

    async def close(self):
        self.accepting = False
        self._clear_speech()
        retire_floor(self, advance=False)
        for entry in tuple(self._queue):
            self._finish(entry, "CLOSED", advance=False)
        self._cancel_offer()
        tasks = tuple(self._offer_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await super().close()
