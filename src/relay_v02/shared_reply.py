"""Shared dialogue separates the communicative aim from its factual basis."""

import json
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from itertools import permutations
from math import isfinite
from re import escape, finditer, fullmatch, search

from .chat import MAX_CHAT_CHARS, SpeakingOpportunity, SpeechBinding, valid_text
from .dialogue_memory import DialogueFact
from .disclosure import SharedContext
from .display_names import valid_localized_name
from .observations import observed_block_name, observed_entity_kind, valid_value

# This is the audience's positive, bounded live projection, not another Body
# state store. New safe measurement fields can extend this disclosure contract.
LIVE_METERS = ("BodyHealth", "BodyHunger", "BodyInWater", "Stationary")


@dataclass(frozen=True)
class SharedLiveActivity:
    body_available: bool
    observed: tuple[tuple[str, int], ...] = ()
    operation_pending: tuple[str, ...] = ()

    def __post_init__(self):
        if (type(self.body_available) is not bool
                or type(self.observed) is not tuple
                or type(self.operation_pending) is not tuple
                or not self.body_available and (self.observed or self.operation_pending)
                or len(self.observed) > len(LIVE_METERS)
                or any(type(row) is not tuple or len(row) != 2 or row[0] not in LIVE_METERS
                       or type(row[1]) is not int or not valid_value(*row) for row in self.observed)
                or len({row[0] for row in self.observed}) != len(self.observed)
                or len(self.operation_pending) > 32
                or any(type(op) is not str or fullmatch(r"[A-Z][A-Z_]{0,31}", op) is None
                       for op in self.operation_pending)
                or len(set(self.operation_pending)) != len(self.operation_pending)):
            raise ValueError("invalid shared live activity")

    def view(self):
        result = dict(body_available=self.body_available)
        if self.observed:
            result["observed"] = dict(self.observed)
        if self.operation_pending:
            result["operation_pending"] = list(self.operation_pending)
        return result


COMMENT_EXCERPT = 96
MAX_SHARED_OBSERVATIONS = 2
FREE_REPLY_CHARS = 384
RENDER_LANGUAGES = ("ja", "en")
CHAT_EXPRESSIONS = ("neutral", "happy", "angry", "sad", "relaxed", "surprised")

REPLY_PURPOSES = ("ANSWER", "SOCIAL", "QUESTION")
REPLY_BASES = ("OBSERVED", "UNKNOWN", "GENERAL_KNOWLEDGE", "INFERRED", "FEELING", "HEARD", "NONE")
CANONICAL_REPLY_BASES = ("OBSERVED", "UNKNOWN", "HEARD")
# Evidence-free speech choices. Internal TALK kind and basis are derived
# from one ground selection, never a second independent model declaration.
# OPEN does not establish any claim as truth.
TALK_SPEECH_CHARS = 128
# At the old clipping boundary, prefer a complete sentence, never synthesize
# a suffix or transcribe a clipped clause as if it were fully delivered.
TALK_COMPLETION_RESERVE_START = 96
IMPRESSION_CHARS = 128
OBSERVED_LABELS = ("【観測経験】", "[OBSERVED EXPERIENCE]")
# Positive presentation schema of aggregate measured values. A new Body can
# explicitly add a safe measurement kind; arbitrary numeric IDs or coordinates
# must not become shareable merely because their field name ends in before/after.
SHARED_MEASUREMENTS = frozenset(("hunger", "inventory", "material", "product", "cell"))
SHARED_CHANGE_ATTRIBUTES = SHARED_MEASUREMENTS - {"cell"} | {"cell_occupancy"}
RETRIEVAL_BASES = (None, "LEXICAL_CANDIDATE", "SEMANTIC_CANDIDATE", "ASSOCIATIVE_CANDIDATE", "DREAM_CUE_CANDIDATE")


def validate_chat_expressions(choices):
    """Finite optional presentation vocabulary, independent of world semantics."""
    if (type(choices) is not tuple or any(type(item) is not str or item not in CHAT_EXPRESSIONS
                                          for item in choices) or len(set(choices)) != len(choices)):
        raise ValueError("invalid Body chat expressions")
    return choices


def dialogue_scope(speech):
    """Presentation-only handles for the actual current binding, never new authority."""
    def alias(value):
        return sha256(json.dumps(value, ensure_ascii=True).encode()).hexdigest()[:16]

    view = {
        "scope": alias(speech.route),
        "speaker": alias((speech.route, speech.speaker)) if speech.speaker is not None else None,
        "responding_to_us": speech.response_to is not None,
    }
    if isinstance(speech, SpeakingOpportunity):
        view["autonomous"] = True
    if speech.reaction is not None:
        view["reaction"] = speech.reaction
    return view


def comment_stimulus(speech, limit=COMMENT_EXCERPT, *, whole_spans=False):
    """Bound only the current viewer speech; no Memory access or semantic classification."""
    end = min(len(speech.text), limit)
    if whole_spans and end < len(speech.text):
        # Prefer a complete lexical surface span at the bound. If one long span
        # crosses most of it, keep the literal prefix, not a tiny fragment.
        for start, stop, _ in getattr(speech, "words", ()):
            if start < end < stop and start >= limit // 2:
                end = start
                break
    return dict(dialogue_scope(speech), text=speech.text[:end], truncated=end < len(speech.text))


def _number(value):
    return type(value) in (int, float) and abs(value) <= 2**53 and isfinite(value)


def _attribute(name):
    return type(name) is str and fullmatch(r"[a-z][a-z0-9_]{0,47}", name) is not None


def observed_changes(facts):
    """Positive, measured before/after attributes only, excluding identities/derived context.

    The caller supplies the independently validated outcome projection, not
    model output or an arbitrary event payload. Other optional details stay
    outside shared dialogue unless they obtain a similarly typed projection.
    """
    values = dict(facts)
    result = {}
    for key, before in values.items():
        if not isinstance(key, str) or not key.endswith("_before"):
            continue
        attribute = key[:-len("_before")]
        after = values.get(attribute + "_after")
        if (attribute in SHARED_MEASUREMENTS and _number(before) and _number(after)
                and (attribute != "cell" or before in (0, 1) and after in (0, 1))):
            name = "cell_occupancy" if attribute == "cell" else attribute
            result[name] = {"before": before, "after": after}
    return result


@dataclass(frozen=True)
class SharedObservation:
    ref: str
    skill: str
    outcome: str
    reason: str
    subject: tuple[tuple[str, str], ...] = ()
    changes: tuple[tuple[str, int | float, int | float], ...] = ()
    observed_level: str | None = None
    observed_at: str | None = None
    temporal_scope: str | None = None
    display_names: tuple[tuple[str, str, str], ...] = ()
    retrieval_basis: str | None = None
    observed_types: tuple[tuple[str, str], ...] = ()
    scope_relationship: str = "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"

    def __post_init__(self):
        if (self.retrieval_basis not in RETRIEVAL_BASES
                or self.ref not in tuple(f"exp:{i}" for i in range(1, MAX_SHARED_OBSERVATIONS+1))
                or not all(type(value) is str and fullmatch(r"[A-Z][A-Z_0-9]{0,63}", value)
                           for value in (self.skill, self.reason))
                or self.outcome not in ("SUCCESS", "FAILED")
                or type(self.subject) is not tuple or type(self.changes) is not tuple
                or not all(type(row) is tuple and len(row) == 2 and row[0] in (
                    "item", "material", "product", "kind"
                ) and observed_entity_kind(row[1]) for row in self.subject)
                or len({row[0] for row in self.subject}) != len(self.subject)
                or self.scope_relationship not in ("PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN",
                                                    "EARLIER_ACTION_CURRENT_STATE_UNVERIFIED")
                or type(self.observed_types) is not tuple or len(self.observed_types) > 23
                or not all(type(row) is tuple and len(row) == 2
                           and type(row[0]) is str and row[0] in {"block", "crop", "entity", "item"}
                           and (observed_entity_kind(row[1]) if row[0] == "entity"
                                else observed_block_name(row[1])) for row in self.observed_types)
                or len(set(self.observed_types)) != len(self.observed_types)
                or type(self.display_names) is not tuple or len(self.display_names) > 8
                or not all(type(row) is tuple and len(row) == 3
                           and row[0] in ({v for k, v in self.subject if k in {"item","material","product"}}
                                          | {v for _, v in self.observed_types})
                           and valid_localized_name(row[1], row[2]) for row in self.display_names)
                or len({(row[0], row[1]) for row in self.display_names}) != len(self.display_names)
                or not all(type(row) is tuple and len(row) == 3 and _attribute(row[0])
                           and row[0] in SHARED_CHANGE_ATTRIBUTES and _number(row[1]) and _number(row[2])
                           and (row[0] != "cell_occupancy" or row[1] in (0, 1) and row[2] in (0, 1))
                           for row in self.changes)
                or len({row[0] for row in self.changes}) != len(self.changes)
                or self.observed_level is not None and (
                    type(self.observed_level) is not str
                    or fullmatch(r"[a-z0-9_.-]{1,48}:[a-z0-9_./-]{1,64}", self.observed_level) is None)
                or self.temporal_scope not in (None, "HISTORICAL")
                or self.temporal_scope is None and (self.observed_level is not None or self.observed_at is not None)
                or self.observed_at is not None and (
                    type(self.observed_at) is not str or len(self.observed_at) > 64
                    or datetime.fromisoformat(self.observed_at).tzinfo is None)):
            raise ValueError("invalid shared observation")

    @classmethod
    def from_projection(cls, ref, row):
        names = row.get("display_names")
        if names is not None and (type(names) is not dict or set(names) != {"source","subjects"}
                                  or names["source"] != "WorldBodyDisplay"
                                  or type(names["subjects"]) is not dict
                                  or any(type(forms) is not dict for forms in names["subjects"].values())):
            raise ValueError("invalid display name provenance")
        display = tuple((subject, language, text)
                        for subject, forms in names["subjects"].items()
                        for language, text in forms.items()) if names else ()
        return cls(ref, row["skill"], row["outcome"], row["reason"],
                   tuple(row.get("subject", {}).items()),
                   tuple((k, v["before"], v["after"]) for k, v in row.get("changes", {}).items()),
                   row.get("observed_level"), row.get("observed_at"), row.get("temporal_scope"), display,
                   row.get("retrieval_basis"),
                   tuple(tuple(pair) for pair in row.get("observed_types", ())),
                   row.get("scope_relationship", "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"))

    def view(self):
        row = dict(ref=self.ref, skill=self.skill, outcome=self.outcome, reason=self.reason,
                   epistemic_status="REMEMBERED",
                   scope_relationship=self.scope_relationship)
        if self.retrieval_basis is not None:
            row["retrieval_basis"] = self.retrieval_basis
        if self.subject:
            row["subject"] = dict(self.subject)
        if self.observed_types:
            row["observed_types"] = [list(pair) for pair in self.observed_types]
        if self.changes:
            row["changes"] = {k: {"before": a, "after": b} for k, a, b in self.changes}
        if self.display_names:
            names = {}
            for subject, language, name in self.display_names:
                names.setdefault(subject, {})[language] = name
            row["display_names"] = {"source": "WorldBodyDisplay", "subjects": names}
        if self.temporal_scope is not None:
            row["temporal_scope"] = self.temporal_scope
        if self.observed_level is not None:
            row["observed_level"] = self.observed_level
        if self.observed_at is not None:
            row["observed_at"] = self.observed_at
        return row


@dataclass(frozen=True)
class SharedRecallFact:
    """Approved typed semantic material, never a physical action witness.

    The serialized projection is immutable: source/grant IDs remain internal.
    """
    kind: str
    text: str
    epistemic_status: str
    temporal_scope: str
    source: str
    topic: str | None = None
    subjects: tuple[str, ...] = ()
    world: str | None = None
    condition: str | None = None
    verification: str | None = None
    remembered_at: str | None = None
    lenses: tuple[str, ...] = ()
    retrieval_basis: str | None = None

    def __post_init__(self):
        def bounded(value, maximum):
            return type(value) is str and bool(value.strip()) and len(value) <= maximum
        if (self.retrieval_basis not in RETRIEVAL_BASES
                or self.kind not in ("KNOWLEDGE", "UNDERSTANDING", "WILL")
                or not bounded(self.text, 512)
                or self.epistemic_status not in ("HEARD", "REMEMBERED", "INFERRED", "HYPOTHETICAL",
                                                 "UNKNOWN", "OBSERVED", "ACCEPTED_PURPOSE")
                or self.temporal_scope not in ("CURRENT", "HISTORICAL", "UNKNOWN")
                or not bounded(self.source, 64)
                or self.kind == "KNOWLEDGE" and self.epistemic_status in ("OBSERVED","ACCEPTED_PURPOSE")
                or self.kind == "WILL" and (self.epistemic_status != "ACCEPTED_PURPOSE"
                                            or self.temporal_scope != "CURRENT")
                or any(value is not None and not bounded(value, size) for value,size in (
                    (self.topic,128),(self.world,128),(self.condition,512),(self.verification,64)))
                or type(self.subjects) is not tuple or len(self.subjects) > 16
                or any(not bounded(value,128) for value in self.subjects)
                or self.remembered_at is not None and (
                    type(self.remembered_at) is not str or len(self.remembered_at)>64
                    or datetime.fromisoformat(self.remembered_at).tzinfo is None)
                or type(self.lenses) is not tuple or len(self.lenses) > 8
                or any(not bounded(value,64) for value in self.lenses)):
            raise ValueError("invalid shared recall fact")

    def view(self):
        result = dict(kind=self.kind,text=self.text,epistemic_status=self.epistemic_status,
                      temporal_scope=self.temporal_scope,source=self.source)
        for field in ("topic","world","condition","verification","remembered_at"):
            value = getattr(self,field)
            if value is not None:
                result[field]=value
        if self.subjects:
            result["subjects"]=list(self.subjects)
        if self.lenses:
            result["lenses"]=list(self.lenses)
        if self.retrieval_basis is not None:
            result["retrieval_basis"]=self.retrieval_basis
        return result


@dataclass(frozen=True)
class TalkRecall:
    """One bounded, authorized selected-topic snapshot held only in this episode."""
    kind: str
    observations: tuple[SharedObservation, ...] = ()
    facts: tuple[SharedRecallFact, ...] = ()
    binding: SpeechBinding | None = None
    disclosure: SharedContext | None = None
    unavailable: bool = False
    # Internal exact references for current State facts, never model-facing.
    state_fact_refs: tuple[tuple[int, str], ...] = ()

    def __post_init__(self):
        if (self.kind != "RELATED"
                or type(self.binding) is not SpeechBinding or type(self.disclosure) is not SharedContext
                or self.binding.talk is None
                or type(self.unavailable) is not bool
                or self.unavailable and (self.observations or self.facts)
                or type(self.observations) is not tuple or type(self.facts) is not tuple
                or len(self.observations) + len(self.facts) > MAX_SHARED_OBSERVATIONS
                or any(type(row) is not SharedObservation or row.temporal_scope != "HISTORICAL"
                       for row in self.observations)
                or any(type(row) is not SharedRecallFact for row in self.facts)
                or type(self.state_fact_refs) is not tuple
                or any(type(i) is not int or not 0 <= i < len(self.facts)
                       or self.facts[i].kind not in ("UNDERSTANDING", "WILL")
                       or type(ident) is not str or not ident for i, ident in self.state_fact_refs)
                or len({i for i, _ in self.state_fact_refs}) != len(self.state_fact_refs)
                or {i for i, _ in self.state_fact_refs} != {
                    i for i, fact in enumerate(self.facts) if fact.kind in ("UNDERSTANDING", "WILL")}):
            raise ValueError("invalid TALK recall result")


@dataclass(frozen=True)
class ReplyShape:
    purposes: tuple[str, ...]
    bases: tuple[str, ...]
    refs: tuple[tuple[str, ...], ...]
    min_chars: int
    max_chars: int

    def admits(self, purpose, basis, refs, speech):
        return (purpose in self.purposes and basis in self.bases
                and tuple(refs) in self.refs and self.min_chars <= len(speech) <= self.max_chars)


def shared_reply_shapes(observations, *, autonomous=False):
    """One structural contract for the generated JSON grammar and strict parser.

    The finite list of admissible ref lists ensures distinct, presented aliases
    even in a backend that does not implement uniqueItems.
    """
    aliases = tuple(row.ref for row in observations)
    refs = tuple(choice for size in range(1, min(MAX_SHARED_OBSERVATIONS, len(aliases)) + 1)
                 for choice in permutations(aliases, size))
    shapes = []
    purposes = ("SOCIAL", "QUESTION") if autonomous else REPLY_PURPOSES
    # Legacy REPLY keeps its optional natural aside for a host-rendered core.
    minimum = 0
    impression_limit = IMPRESSION_CHARS
    free_limit = FREE_REPLY_CHARS
    if refs:
        shapes.append(ReplyShape(purposes, ("OBSERVED",), refs, minimum, impression_limit))
    shapes.append(ReplyShape(purposes, ("UNKNOWN",) if autonomous else ("UNKNOWN", "HEARD"),
                             ((),), minimum, impression_limit))
    shapes.append(ReplyShape(purposes, ("GENERAL_KNOWLEDGE", "INFERRED", "FEELING"),
                             ((),), 1, free_limit))
    shapes.append(ReplyShape(("SOCIAL", "QUESTION"), ("NONE",), ((),), 1, free_limit))
    return tuple(shapes)


def talk_ground_choices(observations, viewer_facts=(), *, viewer_read=False):
    """One finite evidence choice. The exact alias namespace determines kind.

    A segment may cite multiple distinct sources of the same type, but cannot
    combine observation with heard report or a no-evidence marker. The model
    can express another epistemic kind in a subsequent TALK segment.
    """
    aliases = tuple(row.ref for row in observations)
    viewers = tuple(f"viewer:{i}" for i, _ in enumerate(viewer_facts, 1))
    return {
        **({choice: "VIEWER_RECALL" for n in range(1, min(2, len(viewers)) + 1)
            for choice in permutations(viewers, n)} if viewer_read else {}),
        **{choice: "PAST_SELF" for n in range(1, min(MAX_SHARED_OBSERVATIONS, len(aliases)) + 1)
           for choice in permutations(aliases, n)},
        **({("UNKNOWN_VIEWER",): "UNKNOWN_VIEWER"} if viewer_read else {}),
        ("UNKNOWN_PAST",): "UNKNOWN_PAST",
        ("OPEN",): "OPEN",
    }


@dataclass(frozen=True)
class SharedUtterance:
    # The only text eligible for delivery. All remaining fields are internal.
    text: str
    purpose: str
    basis: str
    observation_refs: tuple[str, ...] = ()
    facts: tuple[SharedObservation, ...] = ()
    factual_core: str = ""
    model_speech: str = ""
    model_speech_included: bool = False
    expression: str | None = None
    talk_kind: str | None = None
    viewer_refs: tuple[str, ...] = ()
    viewer_reports: tuple[DialogueFact, ...] = ()

    def audit_view(self):
        view = dict(purpose=self.purpose, basis=self.basis, refs=list(self.observation_refs),
                    observed_facts=[fact.view() for fact in self.facts],
                    factual_core=self.factual_core, model_speech=self.model_speech,
                    model_speech_verified=False, model_speech_included=self.model_speech_included,
                    proposed_speech=self.text)
        if self.expression is not None:
            view["proposed_expression"] = self.expression
        if self.talk_kind is not None:
            view["talk_kind"] = self.talk_kind
        if self.viewer_refs:
            view["viewer_refs"] = list(self.viewer_refs)
            # Alias resolution for this operator-only proposal inspection.
            # Never expose original quotes, actor/route IDs or DREAM cues.
            view["viewer_reports"] = [dict(row.recent_view(), ref=ref)
                                      for ref, row in zip(self.viewer_refs, self.viewer_reports, strict=True)]
        return view


# Generic language rendering of observed action categories, not gameplay
# instructions, world-specific item lists, or a catalogue of scripted replies.
# Concrete subjects remain bound to the exact typed record internally; a
# future Body can provide an authorized display name. Never pronounce a raw
# registry identifier. The model may name a subject naturally in its speech.
_ACTION_WORDS = {
    "MOVE": ("移動する", "move"),
    "LOOK": ("周囲を見る", "look around"),
    "DIG": ("掘る", "dig"),
    "PICKUP": ("物を拾う", "pick something up"),
    "CRAFT": ("物を作る", "make something"),
    "TABLE_CRAFT": ("物を作る", "make something"),
    "PLACE": ("物を置く", "put something down"),
    "EAT": ("食事をする", "eat"),
    "HARVEST": ("収穫する", "harvest something"),
    "SLEEP": ("眠る", "sleep"),
    "DEPOSIT": ("物を預ける", "put something in storage"),
    "WITHDRAW": ("物を取り出す", "take something out of storage"),
    "USE": ("装備する", "equip something"),
    "EQUIP": ("装備する", "equip something"),
    "UNUSE": ("装備を外す", "unequip something"),
    "UNEQUIP": ("装備を外す", "unequip something"),
}
_MEASUREMENT_WORDS = {
    "hunger": ("満腹度", "My hunger meter"),
    "inventory": ("その品の手持ちの数", "The number of that item I had"),
    "material": ("その材料の数", "The amount of that material"),
    "product": ("そのできた品の数", "The number of that product"),
}


def _observation_sentence(observation, language):
    ja = language == "ja"
    action = _ACTION_WORDS.get(observation.skill, ("その行動をする", "do that"))
    if observation.outcome == "SUCCESS":
        return (f"以前、{action[0]}ことができました。" if ja
                else f"I managed to {action[1]} before.")
    return (f"以前、{action[0]}ことがうまくいかなかったことがあります。" if ja
            else f"I once tried to {action[1]} but did not succeed.")


def _measurement_sentence(key, before, after, language):
    if key == "cell_occupancy":
        if language == "ja":
            states = ("空いている状態", "物がある状態")
            return f"その場所は{states[int(before)]}から{states[int(after)]}になりました。"
        states = ("empty", "occupied")
        return f"That spot went from {states[int(before)]} to {states[int(after)]}."
    words = _MEASUREMENT_WORDS.get(key)
    if words is None:
        return ""
    if language == "ja":
        return f"{words[0]}は{before}から{after}になりました。"
    return f"{words[1]} went from {before} to {after}."


def _render_observed(observations, language):
    # Retain each record's complete supported fact separately; omit a
    # whole additional measurement if the speech bound would be exceeded.
    # The unabridged typed evidence stays in the private audit.
    sep = "" if language == "ja" else " "
    outcomes = []
    measured = []
    for index, observation in enumerate(observations):
        sentence = _observation_sentence(observation, language)
        if index:
            sentence = ("別の時には、" + sentence if language == "ja"
                        else "On another occasion, " + sentence[0].lower() + sentence[1:])
        outcomes.append(sentence)
        measured.append([])
    if len(sep.join(outcomes)) > MAX_CHAT_CHARS:
        return None
    # Every selected outcome has priority, and measurement sentences are
    # kept beside their own outcome instead of being conflated.
    for index, observation in enumerate(observations):
        for key, before, after in observation.changes:
            fact = _measurement_sentence(key, before, after, language)
            combined = [sentence for i, outcome in enumerate(outcomes)
                        for sentence in [outcome, *measured[i]]]
            if fact and len(sep.join(combined + [fact])) <= MAX_CHAT_CHARS:
                measured[index].append(fact)
    return sep.join(sentence for i, outcome in enumerate(outcomes)
                    for sentence in [outcome, *measured[i]])


_RESERVED_BADGES = (*OBSERVED_LABELS, "【印象・未確認】", "[Impression, unverified]",
                    "【対話・未検証】", "[Dialogue, unverified]",
                    "一般知識（未確認・実体験ではない）：", "General knowledge (unverified, not firsthand): ")
_PROTOCOL_WORDS = (*REPLY_PURPOSES, *REPLY_BASES, *RETRIEVAL_BASES[1:], "DIALOGUE", "REMEMBERED", "THINK_REPLY",
                   "SUCCESS", "FAILED", "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN", "POSITIVE", "NEGATIVE", "MIXED")


def _protocol_echo(speech, observations, handles):
    """Reject literal protocol artefacts, not ordinary terms or world topics.

    This prevents direct echoes of our private formatting/known identifiers,
    not arbitrary paraphrases, semantic faults, or general public moderation.
    """
    if any(label in speech for label in _RESERVED_BADGES) or speech.lstrip().startswith(("推測：", "今の気持ち：", "My inference: ", "How I feel now: ")):
        return True
    if search(r"\b(?:exp|viewer):[0-9]+\b", speech):
        return True
    if search(r'["\'](?:purpose|basis|refs|language|speech|understanding_delta|result|relationship|recent_feedback|feedback_confidence|observed_contacts|observed_responses|positive_reactions|negative_reactions|familiarity|expression)["\']\s*:', speech):
        return True
    if search(r"\b(?:hunger|inventory|material|product|cell_occupancy|observed_contacts|observed_responses|positive_reactions|negative_reactions|recent_feedback|feedback_confidence|familiarity)\s*[:=]", speech):
        return True
    words = (*_PROTOCOL_WORDS, *_ACTION_WORDS,
             *(value for row in observations for value in (row.skill, row.reason)))
    if any(search(r"(?<![a-zA-Z0-9_])" + escape(word) + r"(?![a-zA-Z0-9_])", speech)
           for word in words):
        return True
    return any(isinstance(handle, str) and handle and handle in speech for handle in handles)


def complete_talk_segment(speech):
    if len(speech) < TALK_COMPLETION_RESERVE_START:
        return speech
    # Grammar length limits can stop a valid JSON string mid-clause. Keep a
    # complete original sentence prefix, only near the old safety boundary.
    # No language-specific word lists and no host-generated substitute.
    boundaries = tuple(match.end() for match in finditer(
        r'(?:[。！？!?]+[」』”’")）]*|\.+[」』”’")）]*(?=\s|$))', speech))
    if not boundaries:
        return None
    return speech[:boundaries[-1]].rstrip()


def parse_talk_utterance(result, observations, *, handles=(), expressions=(), viewer_facts=(), viewer_read=False):
    """Validate a single ground choice without claiming to verify its prose."""
    fields = {"ground", "speech"} | ({"expression"} if expressions else set())
    if type(result) is not dict or set(result) != fields:
        return None
    ground, speech = result["ground"], result["speech"]
    expression = result.get("expression")
    if (expression is not None and (type(expression) is not str or expression not in expressions)
            or type(ground) is not list or not all(type(item) is str for item in ground)
            or not valid_text(speech) or len(speech) > TALK_SPEECH_CHARS
            or _protocol_echo(speech, observations, handles)
            or search(r"(?<![A-Za-z_])(?:PAST_SELF|UNKNOWN_PAST|VIEWER_RECALL|UNKNOWN_VIEWER)(?![A-Za-z_])", speech)
            or search(r'["\'](?:ground|kind|recall|recall_query|temporal_scope|observed_at|observed_level|remembered_at|verification|lenses|display_names|retrieval_basis)["\']\s*:', speech)):
        return None
    kind = talk_ground_choices(observations, viewer_facts, viewer_read=viewer_read).get(tuple(ground))
    if kind is None:
        return None
    completed = complete_talk_segment(speech)
    if not completed:
        return None
    viewer_refs = tuple(ground) if kind == "VIEWER_RECALL" else ()
    reports = {f"viewer:{i}": row for i, row in enumerate(viewer_facts, 1)}
    selected = tuple(reports[alias] for alias in viewer_refs)
    # A recalled detail must actually be present in the delivered speech;
    # vague recollection or a clipped value is not grounded recall. Literal
    # use of an authorized report does not validate arbitrary prose.
    if any(report.value not in completed for report in selected):
        return None
    observation_refs = tuple(ground) if kind == "PAST_SELF" else ()
    by_ref = {row.ref: row for row in observations}
    facts = tuple(by_ref[ref] for ref in observation_refs)
    return SharedUtterance(completed, "TALK", {"PAST_SELF": "OBSERVED", "OPEN": "OPEN",
                                             "UNKNOWN_PAST": "UNKNOWN", "VIEWER_RECALL": "HEARD",
                                             "UNKNOWN_VIEWER": "UNKNOWN"}[kind],
                           observation_refs, facts, "", speech, True, expression, kind, viewer_refs, selected)


def parse_shared_utterance(result, observations, *, handles=(), expressions=(), autonomous=False,
                           talk=False, viewer_facts=(), viewer_read=False):
    """Validate structure, render natural spoken facts, preserve internal provenance.

    Legacy REPLY retains its deterministic factual core. TALK sends only
    model-written speech: independently bound observed facts remain in the
    private audit, not a textual prefix or proof of the prose's truth.
    Neither mode can mechanically verify arbitrary model prose.
    """
    if type(result) is not dict:
        return None
    if talk:
        return parse_talk_utterance(result, observations, handles=handles, expressions=expressions,
                                    viewer_facts=viewer_facts, viewer_read=viewer_read)
    fields = {"purpose", "basis", "language", "refs", "speech"}
    if expressions:
        fields.add("expression")
    if set(result) != fields:
        return None
    expression = result.get("expression")
    if expression is not None and (type(expression) is not str or expression not in expressions):
        return None
    purpose, basis, language, refs, speech = (result[key] for key in
                                             ("purpose", "basis", "language", "refs", "speech"))
    if (type(refs) is not list or type(speech) is not str or language not in RENDER_LANGUAGES
            or not any(shape.admits(purpose, basis, refs, speech)
                       for shape in shared_reply_shapes(observations, autonomous=autonomous))
            or (speech and not valid_text(speech))
            or _protocol_echo(speech, observations, handles)):
        return None
    facts = ()
    if basis == "OBSERVED":
        by_ref = {row.ref: row for row in observations}
        facts = tuple(by_ref[ref] for ref in refs)
    ja = language == "ja"
    core = ""
    if basis in CANONICAL_REPLY_BASES:
        if basis == "OBSERVED":
            core = _render_observed(facts, language)
        elif basis == "HEARD":
            core = ("今の話は聞きました。自分で確かめたわけではありません。" if ja
                    else "I heard what you said, though I haven't checked it myself.")
        else:
            core = ("今話せる記録からは、そこまでは分かりません。" if ja
                    else "I can't confirm that from what I can share.")
        if not valid_text(core):
            return None
    # Express uncertainty as ordinary speech, not a protocol badge. This
    # does not make free prose semantically true; its audit is still separate.
    bridge = ("細かなところは曖昧です。 " if ja else " I am less sure about the details. ")
    if basis == "OBSERVED" and speech:
        combined = core + (" " if ja else "") + bridge + speech
    else:
        combined = (core + " " + speech).strip() if core else speech
    included = bool(speech)
    if core and len(combined) > MAX_CHAT_CHARS:
        combined, included = core, False
    if not valid_text(combined):
        return None
    return SharedUtterance(combined, purpose, basis, tuple(refs), facts, core, speech, included,
                           expression)
