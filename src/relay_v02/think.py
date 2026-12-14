"""CPU structured output contract for normal chat THINK; no model integration."""

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .chat import SpeechBinding, valid_text
from .state import EPISTEMIC, LENSES, UnderstandingDelta, nonempty, valid_id

if TYPE_CHECKING:
    from .plugins import Ref

# A chat proposal carries a speaker claim, not a verified observation of its content.
CHAT_EPISTEMIC = tuple(status for status in EPISTEMIC if status != "OBSERVED")
MAX_OUTPUT_CHARS = 8192  # CPU fixture safety bound, not a measured inference budget.


@dataclass(frozen=True)
class ReplyInput:
    ref: "Ref"
    binding: SpeechBinding
    prompt: str
    revision: int
    presented_ids: frozenset[str]


@dataclass(frozen=True)
class ReplyResult:
    source: ReplyInput
    text: str
    changes: tuple[UnderstandingDelta, ...]
    delta_status: str


def _object(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError("duplicate key")
    return doc


def _constant(value):
    raise ValueError("nonstandard JSON constant")


def _operation(raw):
    if not isinstance(raw, dict):
        raise ValueError("invalid understanding operation")
    kind, text, epistemic = raw.get("op"), raw.get("text"), raw.get("epistemic_status")
    if not nonempty(text) or len(text) > 512 or epistemic not in EPISTEMIC:
        raise ValueError("invalid understanding content")
    if kind == "ADD" and set(raw) == {"op", "text", "lenses", "epistemic_status"}:
        lenses = raw["lenses"]
        if (
            isinstance(lenses, list)
            and 0 < len(lenses) <= len(LENSES)
            and all(lens in LENSES for lens in lenses)
            and len(set(lenses)) == len(lenses)
        ):
            return UnderstandingDelta(kind, text, epistemic, lenses=tuple(lenses))
    if kind == "MODIFY" and set(raw) == {"op", "id", "text", "epistemic_status"}:
        if isinstance(raw["id"], str) and valid_id(raw["id"]):
            return UnderstandingDelta(kind, text, epistemic, entry_id=raw["id"])
    raise ValueError("unsupported understanding operation")


def parse_reply(source, raw):
    if not isinstance(raw, str) or len(raw) > MAX_OUTPUT_CHARS:
        return None
    try:
        doc = json.loads(raw, object_pairs_hook=_object, parse_constant=_constant)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or set(doc) - {"result", "understanding_delta"}:
        return None
    main = doc.get("result")
    if not isinstance(main, dict) or set(main) != {"reply"} or not valid_text(main["reply"]):
        return None
    delta = doc.get("understanding_delta")
    if delta is None or delta == []:
        return ReplyResult(source, main["reply"], (), "NONE")
    try:
        if not isinstance(delta, list) or len(delta) > 8:
            raise ValueError("invalid delta")
        changes = tuple(_operation(item) for item in delta)
    except (TypeError, ValueError, AttributeError):
        return ReplyResult(source, main["reply"], (), "INVALID")
    return ReplyResult(source, main["reply"], changes, "PROPOSED")
