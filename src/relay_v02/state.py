"""Persistent module state. A1 accepts only initial SELF notes and session starts."""

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4


def now():
    return datetime.now(UTC).isoformat()


def require(condition, message="invalid saved state"):
    if not condition:
        raise ValueError(message)


def valid_time(value):
    return isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None


def valid_id(value):
    return isinstance(value, str) and UUID(value).version == 4 and str(UUID(value)) == value


def nonempty(value):
    return (
        isinstance(value, str)
        and bool(value.strip())
        and all(c.isprintable() or c in "\n\r\t" for c in value)
    )


@dataclass(frozen=True)
class Soul:
    text: str
    version: str = field(init=False)

    def __post_init__(self):
        require(nonempty(self.text), "invalid soul")
        object.__setattr__(self, "version", sha256(self.text.encode()).hexdigest())

    def get_prompt(self, max_chars):
        if len(self.text) <= max_chars:
            return self.text, self.version
        return None


@dataclass
class Understanding:
    revision: int
    entries: list[dict]

    @classmethod
    def initial(cls, texts):
        return cls(
            int(bool(texts)),
            [
                dict(
                    id=str(uuid4()),
                    text=text,
                    lenses=["SELF"],
                    goal_tags=["GENERAL"],
                    epistemic_status="REMEMBERED",
                    source="INITIAL",
                    refs=[],
                    updated_at=now(),
                    reviewed_at=None,
                )
                for text in texts
            ],
        )

    def export(self):
        return asdict(self)

    @classmethod
    def restore(cls, data):
        require(isinstance(data, dict) and set(data) == {"revision", "entries"})
        state = cls(**data)
        require(
            type(state.revision) is int and state.revision >= 0 and isinstance(state.entries, list)
        )
        seen = set()
        for entry in state.entries:
            require(isinstance(entry, dict))
            require(state.revision and valid_id(entry["id"]) and entry["id"] not in seen)
            seen.add(entry["id"])
            require(nonempty(entry["text"]) and valid_time(entry["updated_at"]))
            require(
                entry["lenses"] == ["SELF"]
                and entry["goal_tags"] == ["GENERAL"]
                and entry["epistemic_status"] == "REMEMBERED"
                and entry["source"] == "INITIAL"
                and entry["refs"] == []
                and entry["reviewed_at"] is None
            )
        return state


@dataclass
class Continuity:
    sequence: int = 0
    history: list[dict] = field(default_factory=list)

    def session_started(self, session_id):
        require(
            valid_id(session_id) and not any(e["session_id"] == session_id for e in self.history)
        )
        self.sequence += 1
        self.history.append(
            dict(
                event_id=str(uuid4()),
                session_id=session_id,
                event_type="SESSION_STARTED",
                source="Runtime",
                sequence=self.sequence,
                accepted_at=now(),
            )
        )

    def export(self):
        return asdict(self)

    @classmethod
    def restore(cls, data):
        require(set(data) == {"sequence", "history"})
        state = cls(**data)
        require(
            isinstance(state.history, list)
            and type(state.sequence) is int
            and state.sequence == len(state.history)
        )
        sessions = set()
        for seq, event in enumerate(state.history, 1):
            require(isinstance(event, dict))
            session = event["session_id"]
            require(valid_id(session) and session not in sessions and valid_id(event["event_id"]))
            sessions.add(session)
            require(
                event["event_type"] == "SESSION_STARTED"
                and event["source"] == "Runtime"
                and type(event["sequence"]) is int
                and event["sequence"] == seq
                and valid_time(event["accepted_at"])
            )
        return state
