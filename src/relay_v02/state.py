"""Persistent module state. Initial SELF notes and accepted session and Run events."""

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

from .observations import OPTIONAL, REQUIRED, valid_value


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


LENSES = ("SELF", "WORLD", "BODY")
EPISTEMIC = ("OBSERVED", "REMEMBERED", "INFERRED", "HYPOTHETICAL", "UNKNOWN")


@dataclass(frozen=True)
class UnderstandingDelta:
    op: str
    text: str
    epistemic: str
    lenses: tuple[str, ...] = ()
    entry_id: str | None = None


def _think_reference(ref):
    return (
        isinstance(ref, dict)
        and set(ref) == {"session_id", "run_id", "request_id", "speech_event"}
        and all(valid_id(ref[key]) for key in ("session_id", "run_id", "request_id"))
        and type(ref["speech_event"]) is int
        and ref["speech_event"] >= 0
    )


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

    def apply_think(self, revision, presented, operations, ref):
        """Return accepted before/after changes; validation is atomic."""
        require(revision == self.revision, "stale understanding revision")
        require(_think_reference(ref), "invalid understanding provenance")
        positions = {entry["id"]: index for index, entry in enumerate(self.entries)}
        next_entries = list(self.entries)
        accepted, touched = [], set()
        for op in operations:
            require(
                isinstance(op, UnderstandingDelta)
                and nonempty(op.text)
                and len(op.text) <= 512
                and op.epistemic in EPISTEMIC,
                "invalid understanding operation",
            )
            if op.op == "ADD":
                require(
                    op.entry_id is None
                    and op.lenses
                    and all(lens in LENSES for lens in op.lenses)
                    and len(set(op.lenses)) == len(op.lenses),
                    "invalid ADD",
                )
                before = None
                after = dict(id=str(uuid4()), lenses=list(op.lenses), goal_tags=[])
            else:
                entry_id = op.entry_id
                require(
                    op.op == "MODIFY"
                    and not op.lenses
                    and entry_id in presented
                    and entry_id in positions
                    and entry_id not in touched,
                    "MODIFY target not presented or already updated",
                )
                touched.add(entry_id)
                before = self.entries[positions[entry_id]]
                if before["text"] == op.text and before["epistemic_status"] == op.epistemic:
                    continue
                after = before.copy()
            after.update(
                text=op.text,
                epistemic_status=op.epistemic,
                source="THINK",
                refs=[ref.copy()],
                updated_at=now(),
                reviewed_at=None,
            )
            if before is None:
                next_entries.append(after)
            else:
                next_entries[positions[before["id"]]] = after
            accepted.append({"op": op.op, "before": before, "after": after})
        if accepted:
            self.entries = next_entries
            self.revision += 1
        return accepted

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
            if entry["source"] == "INITIAL":
                require(
                    entry["lenses"] == ["SELF"]
                    and entry["goal_tags"] == ["GENERAL"]
                    and entry["epistemic_status"] == "REMEMBERED"
                    and entry["refs"] == []
                    and entry["reviewed_at"] is None
                )
            else:
                lenses = entry["lenses"]
                refs = entry["refs"]
                require(
                    entry["source"] == "THINK"
                    and len(entry["text"]) <= 512
                    and isinstance(lenses, list)
                    and bool(lenses)
                    and all(lens in LENSES for lens in lenses)
                    and len(set(lenses)) == len(lenses)
                    and (entry["goal_tags"] == [] or entry["goal_tags"] == ["GENERAL"])
                    and entry["epistemic_status"] in EPISTEMIC
                    and isinstance(refs, list)
                    and len(refs) == 1
                    and _think_reference(refs[0])
                    and entry["reviewed_at"] is None
                )
        return state


@dataclass
class Continuity:
    sequence: int = 0
    history: list[dict] = field(default_factory=list)

    max_events = 4096
    max_bytes = 4 * 1024 * 1024

    def __post_init__(self):
        self._listeners = []
        self._bytes = sum(self.size(e) for e in self.history)

    @staticmethod
    def size(event):
        return len(json.dumps(event, ensure_ascii=False).encode())

    def subscribe(self, listener):
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def session_started(self, session_id):
        require(
            valid_id(session_id) and not any(e["session_id"] == session_id for e in self.history)
        )
        self.record(session_id, "SESSION_STARTED", "Runtime", {})

    def record(self, session_id, event_type, source, payload):
        self.sequence += 1
        self.history.append(
            dict(
                event_id=str(uuid4()),
                session_id=session_id,
                event_type=event_type,
                source=source,
                payload=payload,
                sequence=self.sequence,
                accepted_at=now(),
            )
        )

        event = self.history[-1]
        self._bytes += self.size(event)
        while len(self.history) > self.max_events or self._bytes > self.max_bytes:
            self._bytes -= self.size(self.history.pop(0))
        for listener in tuple(self._listeners):
            listener(event)

    def recent(self, limit=4):
        results = []
        for event in reversed(self.history):
            if event["event_type"] == "RUN_ENDED":
                results.append(event)
                if len(results) == limit:
                    break
        return results

    def export(self):
        data = asdict(self)
        if self.sequence > len(self.history):
            data["discarded"] = self.sequence - len(self.history)
        return data

    @classmethod
    def restore(cls, data):
        require(isinstance(data, dict))
        data = dict(data)
        discarded = data.pop("discarded", 0)
        require(type(discarded) is int and discarded >= 0)
        require(set(data) == {"sequence", "history"} and isinstance(data["history"], list))
        state = cls(**data)
        require(
            type(state.sequence) is int
            and state.sequence == discarded + len(state.history)
            and (state.history or not state.sequence)
            and state._bytes <= cls.max_bytes
            and len(state.history) <= cls.max_events
        )
        current = None
        sessions = set()
        for seq, event in enumerate(state.history, discarded + 1):
            require(isinstance(event, dict))
            session = event["session_id"]
            require(valid_id(session) and valid_id(event["event_id"]))
            require(
                type(event["sequence"]) is int
                and event["sequence"] == seq
                and valid_time(event["accepted_at"])
            )
            kind = event["event_type"]
            if kind == "SESSION_STARTED":
                require(session not in sessions and event["source"] == "Runtime")
                sessions.add(session)
                current = session
                continue
            if discarded and current is None:
                current = session
                sessions.add(session)
            require(session in sessions and session == current)
            if kind in ("BODY_DIED", "BODY_RESTORED"):
                body = event["payload"]
                require(
                    event["source"] == "Perception"
                    and isinstance(body, dict)
                    and set(body) == {"target", "body_epoch", "frame_sequence"}
                    and body["target"] == "self"
                    and type(body["body_epoch"]) is int and body["body_epoch"] > 0
                    and type(body["frame_sequence"]) is int and body["frame_sequence"] >= 0
                )
                continue
            require(event["source"] in ("Execution", "Reflex"))
            require(kind in ("SELECTED", "RUN_STARTED", "RUN_ENDED"))
            payload = event["payload"]
            require(
                isinstance(payload, dict)
                and valid_id(payload["run_id"])
                and valid_id(payload["request_id"])
                and nonempty(payload["skill_id"])
                and nonempty(payload["goal_id"])
                and nonempty(payload["identifier"])
                and type(payload["version"]) is int
                and payload["version"] >= 1
                and type(payload["before_sequence"]) is int
                and payload["before_sequence"] >= 0
                and nonempty(payload["target"])
                and valid_observation(payload["before"])
            )
            if kind == "RUN_ENDED":
                require(
                    payload["outcome"] in ("SUCCESS", "FAILED", "UNKNOWN", None)
                    and nonempty(payload["reason"])
                    and valid_observation(payload["after"])
                    and type(payload["after_sequence"]) is int
                    and payload["after_sequence"] >= payload["before_sequence"]
                )
        return state


def valid_observation(values):
    return (
        isinstance(values, dict)
        and REQUIRED.keys() <= values.keys()
        and all(
            key not in values or valid_value(kind, values[key])
            for fields in (REQUIRED, OPTIONAL)
            for key, (kind, _) in fields.items()
        )
    )
