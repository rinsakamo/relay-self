"""E9 typed communication intent. Surface evidence is not semantic identity."""
from dataclasses import dataclass
from hashlib import sha256
from unicodedata import category

from .channels import ChannelRef
from .state import nonempty, require

MAX_MEMBERS = 8
MAX_TERMS = 6
MAX_SEGMENTS = 8


def _alias(value):
    return sha256(value.encode()).hexdigest()[:12]


def _script(char):
    code = ord(char)
    if char.isspace():
        return "SPACE"
    if 0x3040 <= code <= 0x309f:
        return "HIRAGANA"
    if 0x30a0 <= code <= 0x30ff or 0xff66 <= code <= 0xff9f:
        return "KATAKANA"
    if 0x3400 <= code <= 0x9fff or 0x20000 <= code <= 0x3134f:
        return "HAN"
    if char.isalnum() or category(char).startswith("M"):
        return "WORD"
    return "PUNCTUATION"


def surface_words(text):
    """Lossless offsets for lexical *surface spans*, not Japanese morphology.

    No dictionary, keyword inference, negation stripping or entity resolution.
    A more capable language tokenizer can refine these spans without changing
    raw source evidence, Audience, or delivery authority.
    """
    rows = []
    start = 0
    for i, char in enumerate(text):
        kind = _script(char)
        if i == 0:
            continue
        prev = _script(text[i - 1])
        if kind != prev or kind == "PUNCTUATION":
            if prev != "SPACE":
                rows.append((start, i, text[start:i]))
            start = i
    if text and _script(text[-1]) != "SPACE":
        rows.append((start, len(text), text[start:]))
    return tuple(rows)


@dataclass(frozen=True)
class Topic:
    kind: str
    terms: tuple[str, ...] = ()

    def __post_init__(self):
        require(self.kind in ("SURFACE", "UNKNOWN", "OPEN")
                and type(self.terms) is tuple and len(self.terms) <= MAX_TERMS
                and all(nonempty(t) and len(t) <= 32 for t in self.terms)
                and bool(self.terms) == (self.kind == "SURFACE"), "invalid TALK topic")

    @classmethod
    def observed(cls, words):
        terms = tuple(text[:32] for _, _, text in words
                      if any(ch.isalnum() for ch in text))[:MAX_TERMS]
        return cls("SURFACE", terms) if terms else cls("UNKNOWN")

    def view(self):
        return {"kind": self.kind, "surface_terms": list(self.terms)}


@dataclass(frozen=True)
class Audience:
    kind: str
    actors: tuple[str, ...] = ()
    names: tuple[str, ...] = ()

    def __post_init__(self):
        n = len(self.actors)
        require(type(self.actors) is tuple and type(self.names) is tuple
                and all(nonempty(actor) and len(actor) <= 512 for actor in self.actors)
                and len(set(self.actors)) == n and len(self.names) in (0, n)
                and all(nonempty(name) and len(name) <= 64 for name in self.names)
                and ((self.kind == "INDIVIDUAL" and n == 1)
                     or (self.kind == "GROUP" and 2 <= n <= MAX_MEMBERS)
                     or (self.kind in ("ALL", "SELF") and n == 0)), "invalid TALK audience")

    def view(self, *, minimum=False):
        return {"kind": self.kind, "members": [
            {"alias": _alias(actor), **({"name": self.names[i][:16]}
             if self.names and not minimum else {})}
            for i, actor in enumerate(self.actors)]}


@dataclass(frozen=True)
class TalkTarget:
    topic: Topic
    audience: Audience
    route: str
    channel: ChannelRef | None = None

    def __post_init__(self):
        require((self.channel is None or type(self.channel) is ChannelRef and self.channel.route == self.route)
                and type(self.topic) is Topic and type(self.audience) is Audience
                and nonempty(self.route) and len(self.route) <= 512, "invalid TALK target")

    def view(self, *, minimum=False):
        topic = self.topic.view()
        if minimum:
            topic["surface_terms"] = [t[:8] for t in self.topic.terms[:2]]
        result = {"topic": topic, "audience": self.audience.view(minimum=minimum),
                  "visibility": {"route": _alias(self.route), "kind": (
                      self.channel.visibility if self.channel is not None else "SHARED_STUDIO")}}
        if self.channel is not None:
            result["channel"] = self.channel.view()
        return result

    def key(self, sequence):
        key = repr((self.audience.kind, self.audience.actors))
        if self.channel is not None:
            key = repr((self.channel.route, self.channel.generation, key))
        return f"talk:{sequence:016d}:{_alias(key)}"


def talk_view(target, prior=(), remaining=1):
    require(type(prior) is tuple and len(prior) < MAX_SEGMENTS
            and all(nonempty(t) and len(t) <= 512 for t in prior)
            and type(remaining) is int and 1 <= remaining <= MAX_SEGMENTS
            and len(prior) + remaining <= MAX_SEGMENTS, "invalid TALK recent/budget")
    return {"target": target.view(), "acknowledged_segments": list(prior),
            "segments_remaining": remaining}


def talk_perspective(target, speaker):
    """Explicit roles over the existing exact binding, not separate identities.

    Soul is the only identity/persona source. Speaker and Audience are actual
    distinct positions; a viewer may also occupy the addressed Audience.
    """
    return {"self": {"source": "Soul"},
            "speaker": None if speaker is None else {"alias": _alias(speaker), "source": "speech"},
            "audience": {"source": "talk.target.audience", "kind": target.audience.kind}}
