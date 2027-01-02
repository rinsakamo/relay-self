"""A bounded projection of witnessed contact, not a trust or authority system."""
from dataclasses import dataclass
from datetime import datetime

from .experience_confidence import decayed_weight

REACTIONS = ("POSITIVE", "NEGATIVE")
# Social encounters can remain relevant across days, unlike physical offers.
CONTACT_HALF_LIFE_MS = 7 * 24 * 60 * 60 * 1000
RELATIONSHIP_LIMIT = 32
RELATIONSHIP_EVENTS = ("SPEECH_CONTACT_OBSERVED", "SPEECH_RESPONSE_OBSERVED")


@dataclass(frozen=True)
class RelationshipView:
    route: str
    speaker: str
    contacts: int
    responses: int
    positive: int
    negative: int
    familiarity: int
    feedback: str
    confidence: int

    def __post_init__(self):
        if (not isinstance(self.route, str) or not self.route or
                not isinstance(self.speaker, str) or not self.speaker or
                any(type(n) is not int for n in (self.contacts, self.responses, self.positive,
                                                 self.negative, self.familiarity, self.confidence)) or
                not 0 <= self.positive + self.negative <= self.responses <= self.contacts <= RELATIONSHIP_LIMIT or
                min(self.positive, self.negative) < 0 or self.contacts == 0 or
                not 0 <= self.familiarity <= 3 or not 0 <= self.confidence <= 3 or
                self.feedback not in ("UNKNOWN", "MIXED", *REACTIONS) or
                (self.feedback in ("UNKNOWN", "MIXED")) != (self.confidence == 0) or
                self.feedback == "POSITIVE" and not self.positive or
                self.feedback == "NEGATIVE" and not self.negative or
                self.feedback == "MIXED" and not (self.positive and self.negative)):
            raise ValueError("invalid relationship projection")

    def view(self):
        # The binding, record IDs and raw messages stay private. These are
        # counts in a bounded sample, never a lifetime count.
        return dict(observed_contacts=self.contacts, observed_responses=self.responses,
                    positive_reactions=self.positive, negative_reactions=self.negative,
                    familiarity=self.familiarity, recent_feedback=self.feedback,
                    feedback_confidence=self.confidence)


def _band(weight):
    return 3 if weight >= 3 else 2 if weight >= 1.5 else 1 if weight >= .25 else 0


def relationship_view(rows, *, route, speaker, at):
    """Fold a newest-first sample of exact, earlier accepted observations.

    Only one latest explicit rating of an output per viewer/session contributes
    to reaction evidence. Plain comments and successful sends are not ratings.
    """
    contacts = responses = positive = negative = 0
    familiarity = good = bad = 0.0
    seen = set()
    for session, observed_at, payload in rows:
        try:
            elapsed = (datetime.fromisoformat(at) - datetime.fromisoformat(observed_at)).total_seconds() * 1000
        except (TypeError, ValueError):
            continue
        if elapsed < 0:
            continue
        weight = decayed_weight(1, elapsed, half_life_ms=CONTACT_HALF_LIFE_MS)
        contacts += 1
        familiarity += weight
        response = payload.get("response_to")
        if response is None:
            continue
        responses += 1
        reaction = payload.get("reaction")
        key = session, response
        if reaction not in REACTIONS or key in seen:
            continue
        seen.add(key)
        if reaction == "POSITIVE":
            positive += 1
            good += weight
        else:
            negative += 1
            bad += weight
    if not contacts:
        return None
    # Opposing and stale evidence does not become a confident preference.
    confidence = _band(abs(good - bad))
    feedback = ("POSITIVE" if good > bad else "NEGATIVE") if confidence else (
        "MIXED" if _band(good) and _band(bad) else "UNKNOWN")
    return RelationshipView(route, speaker, contacts, responses, positive, negative,
                            _band(familiarity), feedback, confidence)
