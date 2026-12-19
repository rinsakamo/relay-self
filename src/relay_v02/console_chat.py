"""Optional existing Paper capabilities. No server connection or command transport."""

import asyncio
import json
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .state import require

FEED_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")
PAPER_TIMEOUT = 2


async def _before_deadline(operation, *args):
    # A callback may suppress cancellation, or finish without yielding at all.
    async with asyncio.timeout(PAPER_TIMEOUT) as guard:
        value = await operation(*args)
    if guard.expired() or asyncio.get_running_loop().time() >= guard.when():
        raise TimeoutError
    return value


def _line(value):
    require(isinstance(value, str) and len(value) <= 256, "invalid chat text")
    normalized = "".join(" " if unicodedata.category(c) == "Zs" else c for c in value)
    require(
        normalized.isprintable()
        and normalized.strip()
        and "§" not in normalized
        and len(normalized.encode("utf-16-le")) <= 512,
        "not a plain public line",
    )
    return normalized


@dataclass(frozen=True)
class PublicLine:
    """Plain display data from the already-authorized Paper public feed."""

    speaker: str
    text: str
    # A stable, source-issued event key (never derived from the message text).
    # A source with no keys is limited to a 50-line rolling snapshot.
    key: str | None = None

    def display(self):
        name = _line(self.speaker)
        require(len(name) <= 32)
        return dict(speaker=name, text=_line(self.text))


@dataclass(frozen=True)
class OracleLine:
    text: str

    def __post_init__(self):
        text = _line(self.text)
        require(not text.lstrip().startswith("/"), "commands not allowed")
        object.__setattr__(self, "text", text)

    def component(self):
        # Plain data, not a server command. No caller-controlled speaker, scope,
        # formatting, click event, source identity or destination.
        return {"text": "[Oracle] ", "extra": [{"text": self.text}]}

    @classmethod
    def parse(cls, body):
        def unique(pairs):
            require(len(pairs) == 1 and pairs[0][0] == "text", "expected one text field")
            return dict(pairs)

        payload = json.loads(body.decode("utf-8"), object_pairs_hook=unique)
        require(isinstance(payload, dict))
        return cls(payload["text"])


@dataclass(frozen=True)
class PaperChat:
    """Never grants World control or a privileged Runtime/Perception input."""

    read: Callable[[], Awaitable[tuple[PublicLine, ...]]] | None = None
    publish: Callable[[OracleLine], Awaitable[str]] | None = None
    lan: bool = False
    allow_public_send: bool = False
    # Request-scoped authorization is mandatory for the managed production seam.
    publish_owned: Callable[..., Awaitable[str]] | None = None

    def __post_init__(self):
        require(self.read is None or callable(self.read))
        require(self.publish is None or callable(self.publish))
        require(self.publish_owned is None or callable(self.publish_owned))
        require(self.publish_owned is None or self.publish is None)
        require(type(self.lan) is bool and type(self.allow_public_send) is bool)
        require(
            ((self.publish is not None) or (self.publish_owned is not None)) == self.allow_public_send,
            "both explicit public permission and a typed publisher are required",
        )

    async def snapshot(self, first=None):
        view = dict(
            management="UNAVAILABLE",
            read="UNAVAILABLE",
            can_send=self.allow_public_send,
            messages=[],
        )
        if self.read is not None:
            try:
                rows = await _before_deadline(self.read)
                require(isinstance(rows, tuple) and len(rows) <= 200)
                require(all(type(row) is PublicLine for row in rows))
                keys = [row.key for row in rows]
                if any(key is not None for key in keys):
                    require(all(type(key) is str and FEED_KEY.fullmatch(key) for key in keys))
                    require(len(set(keys)) == len(keys))
                    # Window from the first visible event; never deduplicate repeated text.
                    start = -50 if first is None else keys.index(first) if first in keys else 0
                    shown = rows[start:]
                    messages = [row.display() for row in shown]
                    view.update(messages=messages, first=shown[0].key)
                    if first is not None and first not in keys:
                        view["gap"] = True
                else:
                    require(len(rows) <= 50)
                    view["messages"] = [row.display() for row in rows]
                view["read"] = "OK"
            except Exception:
                # A broken Paper feed must not fail Console polling or leak server details.
                pass
        return view

    async def send(self, line, *, authorize=None, issue_authorized=None):
        if self.publish_owned is not None:
            if not callable(authorize) or not callable(issue_authorized):
                return {"status": "REJECTED"}
            require(type(line) is OracleLine)
            try:
                result = await self.publish_owned(line, authorize=authorize, issue_authorized=issue_authorized)
                if type(result) is str and result in ("ACCEPTED", "REJECTED", "BUSY", "UNAVAILABLE"):
                    return {"status": result}
            except Exception:
                pass
            return {"status": "UNKNOWN"}
        if self.publish is None:
            return {"status": "UNAVAILABLE"}
        require(type(line) is OracleLine)
        try:
            result = await _before_deadline(self.publish, line)
            if type(result) is str and result in ("ACCEPTED", "REJECTED"):
                return {"status": result}
        except Exception:
            pass  # Never log dialogue or replay a request whose outcome is unclear.
        return {"status": "UNKNOWN"}
