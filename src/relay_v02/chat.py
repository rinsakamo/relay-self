"""Values crossing the B4 chat path; no conversation service or queue."""

from dataclasses import dataclass, field, replace
from datetime import datetime

from .channels import ActorRef, ChannelRef, channel_identity
from .relationship import REACTIONS
from .state import nonempty, require, valid_id
from .talk import Audience, TalkTarget, Topic, surface_words

MAX_CHAT_CHARS = 512


def valid_text(text):
    return nonempty(text) and len(text) <= MAX_CHAT_CHARS


@dataclass(frozen=True)
class Speech:
    sequence: int
    text: str
    speaker: str | None  # Adapter-proven identity, not a name parsed from text.
    route: str | None  # Opaque output destination provided by the adapter.
    response_to: str | None = None  # Adapter-correlated delivered response in this Session.
    reaction: str | None = None  # Explicit adapter-observed rating, never inferred from text.
    display_name: str | None = None  # Adapter display label, not identity.
    actor: ActorRef | None = field(default=None, kw_only=True)
    event_id: str | None = field(default=None, kw_only=True)  # Provider-proven event ID, not text.

    def __post_init__(self):
        require(type(self.sequence) is int and self.sequence >= 0, "invalid speech sequence")
        require(valid_text(self.text), "invalid speech text")
        require(self.response_to is None or (self.speaker is not None and self.route is not None
                and valid_id(self.response_to)), "invalid response correlation")
        require(self.reaction is None or (self.response_to is not None and self.reaction in REACTIONS),
                "invalid explicit reaction")
        require(self.display_name is None or (self.speaker is not None and nonempty(self.display_name)
                and len(self.display_name) <= 64), "invalid display label")
        require(self.actor is None or type(self.actor) is ActorRef and self.speaker is not None,
                "invalid verified speech actor")
        require(self.event_id is None or nonempty(self.event_id) and len(self.event_id) <= MAX_CHAT_CHARS,
                "invalid provider speech id")
        for value in (self.speaker, self.route):
            require(value is None or (nonempty(value) and len(value) <= MAX_CHAT_CHARS))


    @property
    def words(self):
        return surface_words(self.text)


@dataclass(frozen=True)
class SpeakingOpportunity:
    """Body-observed open floor with an audience, not incoming speech.

    No owner/viewer text or hidden Will payload can be embedded in this fact.
    The shared Self may elect to greet, share permitted history or stay silent.
    """

    sequence: int
    route: str
    audiences: tuple[Audience, ...] = ()  # Explicit Body floor, no text authority.
    topic: Topic = field(default_factory=lambda: Topic("OPEN"), kw_only=True)

    def __post_init__(self):
        require(type(self.sequence) is int and self.sequence >= 0, "invalid opening sequence")
        require(nonempty(self.route) and len(self.route) <= MAX_CHAT_CHARS, "invalid opening scope")
        require(type(self.topic) is Topic and type(self.audiences) is tuple and len(self.audiences) <= 4
                and all(type(a) is Audience for a in self.audiences)
                and len({(a.kind, a.actors) for a in self.audiences}) == len(self.audiences),
                "invalid floor audiences")

    @property
    def text(self):
        return ("An observed speaking floor is open." if self.audiences else
                "An audience is present and the floor is open.")

    speaker = None
    response_to = None
    reaction = None


@dataclass(frozen=True)
class SpeechBinding:
    session_id: str
    speech: Speech | SpeakingOpportunity
    talk: TalkTarget | None = None
    channel: ChannelRef | None = field(default=None, kw_only=True)
    accepted_order: int | None = field(default=None, kw_only=True)
    relationship_actor: str | None = field(default=None, kw_only=True)
    relationship_aliases: tuple[str, ...] = field(default=(), kw_only=True)

    @property
    def source_key(self):
        return channel_identity(self)

    def __post_init__(self):
        require(self.channel is None or type(self.channel) is ChannelRef and self.channel.route == self.speech.route,
                "invalid speech channel binding")
        require(self.accepted_order is None or type(self.accepted_order) is int and self.accepted_order >= 0,
                "invalid accepted speech order")
        require(self.relationship_actor is None or (isinstance(self.speech, Speech) and self.speech.actor is not None
                and self.relationship_actor == self.speech.actor.key
                and type(self.relationship_actor) is str and len(self.relationship_actor) == 64
                and all(c in "0123456789abcdef" for c in self.relationship_actor)),
                "invalid verified relationship binding")
        require(type(self.relationship_aliases) is tuple and len(set(self.relationship_aliases))
                == len(self.relationship_aliases) <= 8 and all(type(value) is str and len(value) == 64
                    and all(c in "0123456789abcdef" for c in value) for value in self.relationship_aliases)
                and (not self.relationship_aliases or self.relationship_actor in self.relationship_aliases),
                "invalid verified relationship aliases")
        if self.talk is None:
            return
        require(type(self.talk) is TalkTarget and self.talk.route == self.speech.route
                and self.talk.channel == self.channel,
                "TALK source/scope mismatch")
        if isinstance(self.speech, Speech):
            require(self.talk.audience.kind == "INDIVIDUAL"
                    and self.talk.audience.actors == (self.speech.speaker,)
                    and self.talk.audience.names == ((self.speech.display_name,) if self.speech.display_name else ())
                    and self.talk.topic == Topic.observed(self.speech.words),
                    "TALK source does not establish audience/topic")
        else:
            require(self.talk.audience in self.speech.audiences
                    and self.talk.topic == self.speech.topic, "unknown TALK opening")


# A bounded, same-participant projection of actual dialogue events. This is
# Recent/Context data, not a second memory owner or evidence of reported facts.
MAX_RECENT_DIALOGUE = 3
MAX_DIALOGUE_SCAN = 256
RECENT_NOTE_CHARS = 48



def recent_note(value, *raw_sources, handles=()):
    """Bounded optional interpretation, never a raw transcript echo.

    Literal duplication and internal handles are structural checks, not
    semantic rewriting or a truth classifier. Unknown meanings remain absent.
    """
    if (type(value) is not str or not 1 <= len(value) <= RECENT_NOTE_CHARS
            or not value.isprintable() or value.strip() != value
            or any(type(raw) is str and raw and (value in raw or raw in value) for raw in raw_sources)
            or any(type(handle) is str and handle and handle in value for handle in handles)):
        return None
    return value


def _event_time(event):
    value = event.get("accepted_at")
    try:
        if type(value) is str and len(value) <= 64 and datetime.fromisoformat(value).tzinfo is not None:
            return value
    except ValueError:
        pass
    return None


def current_speech_view(binding):
    """One current Perception quotation, explicitly not the Self's words."""
    speech = binding.speech
    if isinstance(speech, SpeakingOpportunity):
        return {"source": "PERCEPTION", "role": "OPEN_FLOOR", "description": speech.text}
    return {"source": "PERCEPTION", "role": "CURRENT_VIEWER", "addressed_to": "SELF",
            "quote": speech.text, "epistemic_status": "HEARD"}


@dataclass(frozen=True)
class DialogueQuote:
    """One actual earlier delivered reply, linked by the Body's response_to."""
    session_id: str
    route: str
    speaker: str
    speech_sequence: int
    request_id: str
    event_id: str
    text: str
    accepted_at: str | None = None

    def __post_init__(self):
        require(all(valid_id(x) for x in (self.session_id, self.request_id, self.event_id))
                and nonempty(self.route) and nonempty(self.speaker)
                and type(self.speech_sequence) is int and self.speech_sequence >= 0
                and valid_text(self.text)
                and (self.accepted_at is None or _event_time({"accepted_at":self.accepted_at})==self.accepted_at),
                "invalid dialogue quotation")

    def matches(self, binding):
        speech = binding.speech
        return (isinstance(speech, Speech) and self.session_id == binding.session_id
                and self.route == speech.route and self.speaker == speech.speaker
                and self.speech_sequence < speech.sequence and self.request_id == speech.response_to)

    def view(self):
        value = {"source": "DELIVERED_SPEECH", "speaker": "SELF", "audience": "CURRENT_VIEWER",
                 "temporal_scope": "EARLIER_IN_SESSION", "authority": "WORDS_SAID_ONLY", "quote": self.text}
        if self.accepted_at is not None:
            value["accepted_at"] = self.accepted_at
        return value


def correlated_dialogue_quote(binding, history):
    """Do not search raw dialogue by keywords or replay the recent transcript."""
    speech = binding.speech
    if not isinstance(speech, Speech) or speech.response_to is None:
        return None
    found = [e for e in history[-MAX_DIALOGUE_SCAN:] if e.get("session_id") == binding.session_id
             and e.get("event_type") == "SPEECH_SENT" and e.get("source") == "Execution"
             and e.get("payload", {}).get("channel_generation") == (binding.channel.generation if binding.channel else None)
             and e.get("payload", {}).get("request_id") == speech.response_to]
    if len(found) != 1:
        return None
    event, = found
    body = event["payload"]
    if (body.get("audience_kind") not in (None, "INDIVIDUAL")
            or body.get("audience_kind") == "INDIVIDUAL" and body.get("audience_members") != [speech.speaker]):
        return None
    try:
        value = DialogueQuote(binding.session_id, body["route"], body["target"], body["speech_sequence"],
                              body["request_id"], event["event_id"], body["text"], _event_time(event))
    except (KeyError, TypeError, ValueError):
        return None
    return value if value.matches(binding) else None

@dataclass(frozen=True)
class DialogueExchange:
    session_id: str
    route: str
    speaker: str
    speech_sequence: int
    input_event_id: str
    viewer_text: str
    output_event_id: str | None = None
    self_text: str | None = None
    self_truncated: bool = False
    input_at: str | None = None
    reply_at: str | None = None
    talk_body_epoch: int | None = None
    heard_note: str | None = None
    replied_notes: tuple[tuple[int, str], ...] = ()

    def __post_init__(self):
        require(valid_id(self.session_id) and valid_id(self.input_event_id)
                and all(nonempty(v) and len(v) <= MAX_CHAT_CHARS for v in (self.route, self.speaker))
                and type(self.speech_sequence) is int and self.speech_sequence >= 0
                and valid_text(self.viewer_text), "invalid dialogue exchange")
        require((self.output_event_id is None and self.self_text is None)
                or (valid_id(self.output_event_id) and valid_text(self.self_text)),
                "invalid dialogue delivery")
        require(type(self.self_truncated) is bool and (not self.self_truncated or self.self_text is not None),
                "invalid dialogue truncation")
        require((self.talk_body_epoch is None or type(self.talk_body_epoch) is int and self.talk_body_epoch >= 0)
                and (self.heard_note is None or recent_note(self.heard_note, self.viewer_text,
                    handles=(self.route,self.speaker,self.session_id,self.input_event_id)) == self.heard_note)
                and type(self.replied_notes) is tuple and len(self.replied_notes) <= 8
                and tuple(sorted({i for i,_ in self.replied_notes})) == tuple(i for i,_ in self.replied_notes)
                and all(type(i) is int and 1 <= i <= 8 and recent_note(note, self.viewer_text, self.self_text,
                        handles=(self.route,self.speaker,self.session_id,self.input_event_id,self.output_event_id)) == note
                        for i,note in self.replied_notes)
                and (self.self_text is not None or not self.replied_notes), "invalid recent interpretation")

    def matches(self, binding):
        speech = binding.speech
        return (isinstance(speech, Speech) and self.session_id == binding.session_id
                and self.route == speech.route and self.speaker == speech.speaker
                and self.speech_sequence < speech.sequence)

    def view(self):
        # Roles are explicit. Never pronounce/copy actor, Session or event IDs.
        value = {"viewer": self.viewer_text}
        if self.self_text is not None:
            value["self"] = self.self_text
            if self.self_truncated:
                value["self_truncated"] = True
        return value


    def recent_view(self):
        """Speaker-bound past occurrence and optional L2 interpretation.

        No viewer or Self utterance is replayed. Surface Topic is a hint, not
        identity or factual meaning. The real source IDs and text stay internal.
        """
        view = {"speaker": "CURRENT_VIEWER", "source": "PERCEPTION",
                "temporal_scope": "EARLIER_IN_SESSION", "world_scope": "SHARED_INTERFACE",
                "topic": Topic.observed(surface_words(self.viewer_text)).view(),
                "reply": {"speaker": "SELF", "audience": "CURRENT_VIEWER",
                          "delivered": self.self_text is not None}}
        if self.input_at is not None:
            view["accepted_at"] = self.input_at
        if self.reply_at is not None:
            view["reply"]["accepted_at"] = self.reply_at
        if self.talk_body_epoch is not None:
            view["talk_body_epoch"] = self.talk_body_epoch
        if self.heard_note is not None:
            view["heard_meaning"] = self.heard_note
        if self.replied_notes:
            view["reply"]["meanings"] = [{"segment": ordinal, "text": note} for ordinal,note in self.replied_notes]
        if self.heard_note is not None or self.replied_notes:
            view["meaning_status"] = "UNVERIFIED_INTERPRETATION"
        return view


def recent_dialogue(binding, history):
    """Return prior observed conversations with this exact viewer and route.

    A reply is included only if its actual SEND followed the matching input.
    An older/foreign/duplicate/orphaned reply never becomes conversational fact.
    Do not scan durable Memory or retrieve other participants' text.
    """
    speech = binding.speech
    if not isinstance(speech, Speech) or speech.speaker is None or speech.route is None:
        return ()
    groups = {}
    duplicate_inputs = set()
    duplicate_outputs = set()
    talk_progress = {}  # Exact episode and ordered, positively acknowledged segments.
    delivered = {}
    input_events = {}
    terminals = []
    for event in history[-MAX_DIALOGUE_SCAN:]:
        kind = event.get("event_type")
        if event.get("session_id") != binding.session_id:
            continue
        if kind == "RUN_ENDED" and event.get("source") == "Execution":
            if isinstance(event.get("payload",{}).get("dialogue_recent"),dict):
                terminals.append(event)
            continue
        if kind not in ("SPEECH_CONTACT_OBSERVED", "SPEECH_RESPONSE_OBSERVED", "SPEECH_SENT"):
            continue
        payload = event.get("payload", {})
        seq = payload.get("speech_sequence")
        try:
            event_valid = valid_id(event.get("event_id"))
        except (TypeError, ValueError):
            event_valid = False
        if (payload.get("route") != speech.route or payload.get("target") != speech.speaker
                or payload.get("channel_generation") != (binding.channel.generation if binding.channel else None)
                or type(seq) is not int or not 0 <= seq < speech.sequence
                or not valid_text(payload.get("text")) or not event_valid):
            continue
        if kind == "SPEECH_SENT" and event.get("source") == "Execution":
            try:
                request_valid = valid_id(payload.get("request_id"))
            except (TypeError, ValueError):
                request_valid = False
            if not request_valid:
                continue
            if seq in groups and seq not in duplicate_inputs:
                old = groups[seq]
                episode, ordinal = payload.get("talk_episode"), payload.get("segment_index")
                progress = talk_progress.get(seq)
                if seq in duplicate_outputs:
                    continue
                if old.output_event_id is None and (episode is None or ordinal == 1):
                    groups[seq] = replace(old, output_event_id=event["event_id"], self_text=payload["text"],
                                          reply_at=_event_time(event))
                    delivered[seq] = [event]
                    if episode is not None:
                        talk_progress[seq] = (episode, 1, {payload["request_id"]})
                elif (episode is not None and progress is not None and progress[0] == episode
                      and type(ordinal) is int and ordinal == progress[1] + 1
                      and payload["request_id"] not in progress[2]):
                    combined = old.self_text + " " + payload["text"]
                    groups[seq] = replace(old, output_event_id=event["event_id"],
                                          self_text=combined[:MAX_CHAT_CHARS],
                                          self_truncated=old.self_truncated or len(combined) > MAX_CHAT_CHARS,
                                          reply_at=_event_time(event))
                    delivered[seq].append(event)
                    talk_progress[seq] = (episode, ordinal, progress[2] | {payload["request_id"]})
                else:
                    duplicate_outputs.add(seq)
                    groups[seq] = replace(old, output_event_id=None, self_text=None, self_truncated=False,
                                          reply_at=None)
                    delivered.pop(seq, None)
        elif kind != "SPEECH_SENT" and event.get("source") == "Perception":
            if seq in groups:
                duplicate_inputs.add(seq)
            else:
                input_events[seq]=event
                groups[seq] = DialogueExchange(binding.session_id, speech.route, speech.speaker,
                                               seq, event["event_id"], payload["text"], input_at=_event_time(event))
    # Attach optional interpretation only to the exact accepted input and
    # exact independently delivered Self segments of its selected TALK run.
    # A duplicate/foreign/stale terminal is not permission to reinterpret.
    attached = {}
    duplicates = set()
    for event in terminals:
        detail = event["payload"]
        row = detail["dialogue_recent"]
        seq = row.get("speech_sequence")
        if type(seq) is not int or seq not in groups or seq in duplicate_inputs or seq in duplicate_outputs:
            continue
        old = groups[seq]
        run_id = detail.get("run_id")
        terminal_seq=event.get("sequence")
        if (type(terminal_seq) is not int or type(input_events[seq].get("sequence")) is not int
                or terminal_seq<=input_events[seq]["sequence"]
                or type(event.get("event_id")) is not str or not valid_id(event["event_id"])
                or detail.get("skill_id") != "TALK" or detail.get("speech_event") != seq
                or not isinstance(run_id,str) or not valid_id(run_id)
                or row.get("input_event_id") != old.input_event_id or row.get("speaker") != old.speaker
                or row.get("route") != old.route or row.get("audience") != [old.speaker]
                or row.get("channel_generation") != (binding.channel.generation if binding.channel else None)
                or row.get("topic") != Topic.observed(surface_words(old.viewer_text)).view()
                or type(row.get("body_epoch")) is not int or row["body_epoch"] < 0):
            continue
        if seq in attached:
            duplicates.add(seq)
            continue
        handles = (old.route,old.speaker,old.session_id,old.input_event_id,old.output_event_id,run_id)
        heard = recent_note(row.get("heard"), old.viewer_text, handles=handles)
        # No note from an undelivered/mismatched or duplicate segment. Keep
        # the raw sent words and receipt only as internal occurrence evidence.
        sent = {e["payload"]["request_id"]: e["payload"] for e in delivered.get(seq,())
                if e["payload"].get("talk_episode") == run_id
                and type(e.get("sequence")) is int and input_events[seq]["sequence"]<e["sequence"]<terminal_seq}
        proposals = row.get("replies")
        notes = {}
        seen = set()
        ambiguous = set()
        if type(proposals) is list and len(proposals) <= 8:
            for item in proposals:
                if type(item) is not dict or type(item.get("request_id")) is not str:
                    continue
                target = sent.get(item["request_id"])
                if target is None or type(target.get("segment_index")) is not int:
                    continue
                ordinal=target["segment_index"]
                note=recent_note(item.get("note"), old.viewer_text, old.self_text, target["text"],
                                 handles=(*handles,item["request_id"]))
                if ordinal in seen:
                    ambiguous.add(ordinal)
                elif note is not None:
                    notes[ordinal]=note
                seen.add(ordinal)
        attached[seq]=replace(old, talk_body_epoch=row["body_epoch"], heard_note=heard,
                              replied_notes=tuple((k,notes[k]) for k in sorted(notes) if k not in ambiguous))
    found = tuple(attached[k] if k in attached and k not in duplicates else groups[k]
                  for k in sorted(groups) if k not in duplicate_inputs)
    return found[-MAX_RECENT_DIALOGUE:]


def accepted_dialogue_input(binding, history):
    """Source for a claim about the current viewer, not a LLM-supplied ID."""
    speech = binding.speech
    if not isinstance(speech, Speech) or speech.speaker is None or speech.route is None:
        return None
    found = []
    for event in history[-MAX_DIALOGUE_SCAN:]:
        p = event.get("payload", {})
        if (event.get("session_id") == binding.session_id and event.get("source") == "Perception"
                and event.get("event_type") in ("SPEECH_CONTACT_OBSERVED", "SPEECH_RESPONSE_OBSERVED")
                and p.get("target") == speech.speaker and p.get("route") == speech.route
                and p.get("speech_sequence") == speech.sequence and p.get("text") == speech.text
                and p.get("channel_generation") == (binding.channel.generation if binding.channel else None)):
            found.append(event)
    return found[0] if len(found) == 1 else None
