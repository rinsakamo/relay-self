"""Values crossing the B4 chat path; no conversation service or queue."""

from dataclasses import dataclass

from .state import nonempty, require

MAX_CHAT_CHARS = 512


def valid_text(text):
    return nonempty(text) and len(text) <= MAX_CHAT_CHARS


@dataclass(frozen=True)
class Speech:
    sequence: int
    text: str
    speaker: str | None  # Adapter-proven identity, not a name parsed from text.
    route: str | None  # Opaque output destination provided by the adapter.

    def __post_init__(self):
        require(type(self.sequence) is int and self.sequence >= 0, "invalid speech sequence")
        require(valid_text(self.text), "invalid speech text")
        for value in (self.speaker, self.route):
            require(value is None or (nonempty(value) and len(value) <= MAX_CHAT_CHARS))


@dataclass(frozen=True)
class SpeechBinding:
    session_id: str
    speech: Speech
