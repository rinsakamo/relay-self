"""Public, adapter-attested type names: lexical metadata, not identity or experience."""

from dataclasses import dataclass
from re import fullmatch
from unicodedata import category

MAX_DISPLAY_NAMES = 96


def _key(value):
    return type(value) is str and fullmatch(r"[A-Za-z0-9_.:/-]{1,96}", value) is not None


def valid_localized_name(language, text):
    return (type(language) is str
            and fullmatch(r"[a-z]{2,8}(?:[-_][a-z0-9]{2,8}){0,3}", language) is not None
            and type(text) is str and 1 <= len(text) <= 64 and text == text.strip()
            and not any(category(c)[0] == "C" for c in text))


@dataclass(frozen=True)
class DisplayName:
    domain: str
    kind: str
    subject: str
    language: str
    text: str
    source: str
    digest: str | None = None

    def __post_init__(self):
        if (not all(_key(v) for v in (self.domain, self.kind, self.subject))
                or not valid_localized_name(self.language, self.text)
                or self.source not in ("REGISTRY_LANGUAGE", "CLIENT_LANGUAGE")
                or (self.source == "REGISTRY_LANGUAGE" and self.digest is not None)
                or (self.source == "CLIENT_LANGUAGE"
                    and (type(self.digest) is not str or fullmatch(r"[0-9a-f]{40,64}", self.digest) is None))):
            raise ValueError("invalid public display name")

    @property
    def key(self):
        return self.domain, self.kind, self.subject, self.language, self.source


def valid_display_names(rows):
    return (type(rows) is tuple and len(rows) <= MAX_DISPLAY_NAMES
            and all(type(row) is DisplayName for row in rows)
            and len({row.key for row in rows}) == len(rows))
