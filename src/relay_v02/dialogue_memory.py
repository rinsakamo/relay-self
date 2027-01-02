"""Typed, attributed viewer self-reports; never observations of factual truth."""
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from re import finditer

from .chat import Speech, valid_text
from .experience_confidence import decayed_weight

DIALOGUE_ATTRIBUTE_CHARS = 20
DIALOGUE_VALUE_CHARS = 32
DIALOGUE_QUOTE_CHARS = 64
MAX_DIALOGUE_FACTS = 4
DIALOGUE_SOURCE = "DialogueClaim"
DIALOGUE_KIND = "DIALOGUE_CLAIM"
MAX_DIALOGUE_SOURCE_HISTORY = 64
MAX_DIALOGUE_EVIDENCE = 16
HALF_LIFE_MS = 30 * 24 * 60 * 60 * 1000

DIALOGUE_WHERE = (
    "kind='KNOWLEDGE' AND source='DialogueClaim' "
    "AND json_extract(payload,'$.type')='DIALOGUE_CLAIM'"
)


def canonical_dialogue_time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("naive dialogue time")
    return stamp.astimezone(UTC).isoformat(timespec="microseconds")


def reported_sentence(text, quote):
    """Reject quotes from an explicitly interrogative source sentence.

    This is a conservative punctuation safeguard, not semantic proof that a
    declarative sentence is a true self-report. Ordinary mixed self-reports
    and questions are permitted if the selected quote is in the report.
    """
    if not isinstance(text, str) or not isinstance(quote, str) or not quote:
        return False
    sentences = tuple(finditer(r"[^。.!?！？]+[。.!?！？]*", text))
    start = text.find(quote)
    while start >= 0:
        end = start + len(quote)
        containing = tuple(m.group() for m in sentences if m.start() < end and start < m.end())
        if containing and all(not any(ch in sentence for ch in "?？") for sentence in containing):
            return True
        start = text.find(quote, start + 1)
    return False


def declarative_quotes(text):
    """Exact source-derived bounded sentence choices, not generated prose.

    Keep the terminal punctuation as one option and the same complete
    sentence without it as another. Interrogative spans are never offered.
    This is a mechanical form check, not semantic self-report recognition.
    """
    if not isinstance(text, str):
        return ()
    choices = []
    for match in finditer(r"[^。.!?！？]+[。.!?！？]*", text):
        sentence = match.group().strip()
        if any(ch in sentence for ch in "?？"):
            continue
        for quote in (sentence, sentence.rstrip("。.!！")):
            if _clean(quote, DIALOGUE_QUOTE_CHARS) and quote not in choices:
                choices.append(quote)
    return tuple(choices)


def viewer_fact_views(facts):
    """Only bounded same-viewer facts, with request-local aliases, never raw IDs."""
    return [dict(row.recent_view(), ref=f"viewer:{i}") for i, row in enumerate(facts, 1)]


def _clean(value, maximum):
    return type(value) is str and 1 <= len(value) <= maximum and value == value.strip() and value.isprintable()


@dataclass(frozen=True)
class DialogueClaim:
    attribute: str
    value: str
    quote: str

    def __post_init__(self):
        if (not _clean(self.attribute, DIALOGUE_ATTRIBUTE_CHARS) or not _clean(self.value, DIALOGUE_VALUE_CHARS)
                or not _clean(self.quote, DIALOGUE_QUOTE_CHARS) or self.value not in self.quote):
            raise ValueError("invalid viewer claim")

    def validate(self, speech):
        return (type(speech) is Speech and valid_text(speech.text)
                and reported_sentence(speech.text, self.quote))


@dataclass(frozen=True)
class DialogueFact:
    route: str
    speaker: str
    attribute: str
    value: str
    confidence: int
    freshness: str
    corrected: bool
    quote: str
    accepted_at: str | None = None

    def __post_init__(self):
        if (type(self.route) is not str or not self.route or type(self.speaker) is not str or not self.speaker
                or not _clean(self.attribute, DIALOGUE_ATTRIBUTE_CHARS) or not _clean(self.value, DIALOGUE_VALUE_CHARS)
                or not _clean(self.quote, DIALOGUE_QUOTE_CHARS) or self.value not in self.quote
                or type(self.confidence) is not int or not 0 <= self.confidence <= 3
                or self.freshness not in ("FRESH", "AGING", "STALE")
                or type(self.corrected) is not bool
                or self.accepted_at is not None and (type(self.accepted_at) is not str
                    or canonical_dialogue_time(self.accepted_at) != self.accepted_at)):
            raise ValueError("invalid viewer claim projection")

    def view(self):
        # The exact quote was HEARD; the selected attribute and value are
        # an unverified interpretation, even when repeatedly asserted.
        # Never expose raw actor/route ID, provenance ID or timestamps.
        return dict(attribute=self.attribute, value=self.value,
                    quote=self.quote, epistemic_status="HEARD", interpretation="UNVERIFIED",
                    confidence=self.confidence,
                    freshness=self.freshness, corrected=self.corrected)


    def recent_view(self):
        """Current same-viewer report projection, not repeated raw quotation.

        The original exact quote stays in DialogueClaim/Memory for validation.
        The accepted source is HEARD, not proof of the interpreted proposition.
        """
        value = self.view()
        value.pop("quote")
        value["subject"] = "CURRENT_VIEWER"
        value["source"] = "VIEWER_SELF_REPORT"
        if self.accepted_at is not None:
            value["accepted_at"] = self.accepted_at
        return value


def project_dialogue_fact(rows, at, *, route, speaker):
    """Newest exact attribute wins, repeated same value strengthens only HEARD."""
    try:
        current = datetime.fromisoformat(at)
        # Ignore old records whose own stored quote is explicitly a
        # question. An invalid newer claim must not erase a valid report.
        rows = [row for row in rows if reported_sentence(row["quote"], row["quote"])]
        first = rows[0]
        claim = DialogueClaim(first["attribute"], first["value"], first["quote"])
        age = max(0, (current - datetime.fromisoformat(first["accepted_at"])).total_seconds() * 1000)
        if first.get("epistemic_status") != "HEARD" or first.get("interpretation") != "UNVERIFIED":
            return None
        freshness = "FRESH" if age < HALF_LIFE_MS else "AGING" if age < 3 * HALF_LIFE_MS else "STALE"
        weight = 0.0
        corrected = False
        for row in rows:
            if (row.get("epistemic_status") != "HEARD" or row.get("interpretation") != "UNVERIFIED"
                    or row.get("attribute") != claim.attribute):
                break
            previous = DialogueClaim(row["attribute"], row["value"], row["quote"])
            if previous.value != claim.value:
                corrected = True
                break  # evidence before supersession does not strengthen new value
            elapsed = (current - datetime.fromisoformat(row["accepted_at"])).total_seconds() * 1000
            weight += decayed_weight(1, elapsed, half_life_ms=HALF_LIFE_MS)
        confidence = 3 if weight >= 2.5 else 2 if weight >= 1.5 else 1 if weight >= .25 else 0
        return DialogueFact(route, speaker, claim.attribute, claim.value, confidence, freshness, corrected, claim.quote,
                            canonical_dialogue_time(first["accepted_at"]))
    except (ValueError, IndexError, KeyError, TypeError, OverflowError):
        return None


@dataclass(frozen=True)
class DreamDialogue:
    """One accepted viewer source, with opaque identity kept out of DREAM wire."""
    record_id: str
    review_session: str
    digest: str
    text: str
    claim: DialogueClaim | None = None
    prior_attributes: tuple[str, ...] = ()

    def __post_init__(self):
        if (type(self.prior_attributes) is not tuple or len(self.prior_attributes) > MAX_DIALOGUE_FACTS
                or not all(_clean(key, DIALOGUE_ATTRIBUTE_CHARS) for key in self.prior_attributes)
                or len(set(self.prior_attributes)) != len(self.prior_attributes)):
            raise ValueError("invalid prior viewer attribute hints")
        if (not self.record_id or not self.review_session or len(self.digest) != 64
                or not valid_text(self.text) or self.claim is not None and
                (type(self.claim) is not DialogueClaim or not reported_sentence(self.text, self.claim.quote))):
            raise ValueError("invalid DREAM dialogue source")

    def view(self):
        result = dict(subject="ONE_VIEWER", source="ACCEPTED_VIEWER_SPEECH",
                      epistemic_status="HEARD", words=self.text)
        if self.claim is not None:
            result["existing_report"] = dict(attribute=self.claim.attribute, value=self.claim.value,
                                             quote=self.claim.quote, interpretation="UNVERIFIED")
        elif self.prior_attributes:
            # Only same-viewer earlier property keys. No historical values,
            # source IDs, other actor information or additional authority.
            result["prior_attribute_keys"] = list(self.prior_attributes)
        return result


def dialogue_digest(payload):
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()
