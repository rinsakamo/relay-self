"""Persistent module state. Initial SELF notes and accepted session and Run events."""

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

from . import dev_trace as trace
from .observations import OPTIONAL, REQUIRED, valid_value
from .relationship import REACTIONS, RELATIONSHIP_EVENTS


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
    text: str | None = None
    epistemic: str | None = None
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


def _question_reference(ref):
    if not isinstance(ref, dict) or set(ref) != {
        "session_id", "run_id", "request_id", "opening_sequence", "input_sequence", "knowledge_id",
    }:
        return False
    record_id = ref["knowledge_id"]
    if not isinstance(record_id, str):
        return False
    question, sep, index = record_id.partition(":block-prediction:")
    if not sep:
        question, sep, index = record_id.partition(":body-prediction:")
    if not sep:
        question, sep, index = record_id.partition(":action-prediction:")
    try:
        return bool(sep and valid_id(question) and index.isascii() and index.isdecimal()
                    and _dream_reference({k: v for k, v in ref.items() if k != "knowledge_id"}))
    except ValueError:
        return False


def _experience_id(value):
    if not isinstance(value, str):
        return False
    left, sep, right = value.partition(":")
    try:
        return bool(sep and valid_id(left) and valid_id(right))
    except ValueError:
        return False


def _evidence_id(value):
    if _experience_id(value):
        return True
    if not isinstance(value, str):
        return False
    parts = value.split(":")
    if len(parts) != 3 or parts[1] not in {
        "block-prediction", "body-prediction", "action-prediction",
    }:
        return False
    try:
        return valid_id(parts[0]) and parts[2].isascii() and parts[2].isdecimal()
    except ValueError:
        return False


def _record_ids(ref, name, maximum, validator):
    if name not in ref:
        return True
    rows = ref[name]
    return (type(rows) is list and 0 < len(rows) <= maximum
            and all(validator(row) for row in rows) and len(set(rows)) == len(rows))


def _dream_reference(ref):
    required = {"session_id", "run_id", "request_id", "opening_sequence", "input_sequence"}
    try:
        return (
            isinstance(ref, dict)
            and required <= set(ref) <= required | {"experience_ids", "evidence_ids"}
            and all(valid_id(ref[key]) for key in ("session_id", "run_id", "request_id"))
            and type(ref["opening_sequence"]) is type(ref["input_sequence"]) is int
            and 0 <= ref["opening_sequence"] <= ref["input_sequence"]
            and _record_ids(ref, "experience_ids", 2, _experience_id)
            and _record_ids(ref, "evidence_ids", 8, _evidence_id)
            and (not ref.get("evidence_ids") or
                 set(ref.get("experience_ids", ())) <= set(ref["evidence_ids"]))
        )
    except ValueError:
        return False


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

    @property
    def working_world(self):
        # Session-local typed observations are not asserted as durable facts
        # or encoded into the existing Understanding save format.
        from .world_expectations import WorkingWorld

        if not hasattr(self, "_working_world"):
            self._working_world = WorkingWorld()
        return self._working_world

    def apply_think(self, revision, presented, operations, ref):
        """Return accepted before/after changes; validation is atomic."""
        require(_think_reference(ref), "invalid understanding provenance")
        return self._apply(revision, presented, operations, ref)

    def apply_question(self, revision, presented, operations, ref):
        """Optional WORLD-only inference from supplied, independently verified knowledge."""
        require(_question_reference(ref), "invalid question provenance")
        entries = {entry["id"]: entry for entry in self.entries}
        require(all(
            op.op in ("ADD", "MODIFY") and op.epistemic in EPISTEMIC and op.epistemic != "OBSERVED"
            and ((op.op == "ADD" and op.lenses == ("WORLD",)) or
                 (op.op == "MODIFY" and op.entry_id in presented and op.entry_id in entries
                  and entries[op.entry_id]["lenses"] == ["WORLD"]
                  and entries[op.entry_id]["epistemic_status"] != "OBSERVED"))
            for op in operations
        ), "invalid verified understanding operation")
        return self._apply(revision, presented, operations, ref)

    def apply_dream(self, revision, presented, evaluated, operations, ref):
        require(_dream_reference(ref), "invalid review provenance")
        require(
            (presented or ref.get("experience_ids")) and len(evaluated) == len(presented)
            and set(evaluated) == presented,
            "incomplete review",
        )
        return self._apply(revision, presented, operations, ref, review=True)

    def _apply(self, revision, presented, operations, ref, *, review=False):
        trace.emit("understanding.request", ref=ref, review=review, revision=revision,
                   current_revision=self.revision, presented=presented,
                   operations=operations, sensitive=True)
        require(revision == self.revision, "stale understanding revision")
        entries = {entry["id"]: entry for entry in self.entries}
        require(not review or presented <= entries.keys(), "missing review subject")
        if review:
            # The reviewed set is authoritative, including entries deleted
            # during a merge. Carry only their actual direct provenance and
            # current raw experience IDs, not an arbitrary caller-supplied ID.
            evidence = list(ref.get("experience_ids", ()))
            for entry in self.entries:  # persisted order makes truncation stable
                if entry["id"] not in presented:
                    continue
                for prior in entry["refs"]:
                    if prior.get("knowledge_id") is not None:
                        evidence.append(prior["knowledge_id"])
                    evidence.extend(prior.get("experience_ids", ()))
                    evidence.extend(prior.get("evidence_ids", ()))
            require(set(ref.get("evidence_ids", ())) <= set(evidence), "unreviewed evidence")
            ref = {key: value for key, value in ref.items() if key != "evidence_ids"}
            # At most eight direct links; the original evidence records and
            # preceding review history are retained separately in Memory.
            if evidence:
                ref["evidence_ids"] = list(dict.fromkeys(evidence))[:8]
        accepted, touched = [], set()
        timestamp = now()
        for op in operations:
            require(isinstance(op, UnderstandingDelta), "invalid understanding operation")
            if op.op == "DELETE":
                require(
                    review and op.entry_id in presented and op.entry_id in entries
                    and op.entry_id not in touched
                    and op.text is None and op.epistemic is None and not op.lenses,
                    "invalid DELETE",
                )
                touched.add(op.entry_id)
                accepted.append({"op": "DELETE", "before": entries.pop(op.entry_id), "after": None})
                continue
            require(
                nonempty(op.text) and len(op.text) <= 512 and op.epistemic in EPISTEMIC
                and (not review or op.epistemic != "OBSERVED"),
                "invalid understanding content",
            )
            if op.op == "ADD":
                require(
                    op.entry_id is None
                    and op.lenses
                    and all(lens in LENSES for lens in op.lenses)
                    and len(set(op.lenses)) == len(op.lenses),
                    "invalid ADD",
                )
                # Repeating the same verified proposition is not a new
                # understanding. Do not merge different proofs, edits, or text.
                if "knowledge_id" in ref and any(
                    entry["source"] == "THINK" and entry["text"] == op.text
                    and entry["epistemic_status"] == op.epistemic
                    and entry["lenses"] == list(op.lenses) and entry["goal_tags"] == []
                    and len(entry["refs"]) == 1
                    and entry["refs"][0].get("knowledge_id") == ref["knowledge_id"]
                    for entry in entries.values()
                ):
                    continue
                if review and ref.get("evidence_ids") and any(
                    entry["source"] == "DREAM" and entry["text"] == op.text
                    and entry["epistemic_status"] == op.epistemic
                    and entry["lenses"] == list(op.lenses)
                    and entry["refs"][0].get("evidence_ids") == ref["evidence_ids"]
                    for entry in entries.values()
                ):
                    continue
                before = None
                after = dict(id=str(uuid4()), lenses=list(op.lenses), goal_tags=[])
            else:
                entry_id = op.entry_id
                require(
                    op.op == "MODIFY"
                    and not op.lenses
                    and entry_id in presented
                    and entry_id in entries
                    and entry_id not in touched,
                    "MODIFY target not presented or already updated",
                )
                touched.add(entry_id)
                before = entries[entry_id]
                if before["text"] == op.text and before["epistemic_status"] == op.epistemic:
                    continue
                after = before.copy()
            after.update(
                text=op.text,
                epistemic_status=op.epistemic,
                source="DREAM" if review else "THINK",
                refs=[{key: value.copy() if isinstance(value, list) else value for key, value in ref.items()}],
                updated_at=timestamp,
                reviewed_at=timestamp if review else None,
            )
            entries[after["id"]] = after
            accepted.append({"op": op.op, "before": before, "after": after})
        if review:
            for entry_id in presented & entries.keys():
                entries[entry_id] = dict(entries[entry_id], reviewed_at=timestamp)
        next_entries = list(entries.values())
        if self.entries != next_entries:
            self.entries = next_entries
            self.revision += 1
        trace.emit("understanding.apply", review=review, ref=ref,
                   before_revision=revision, after_revision=self.revision,
                   operations=operations, accepted=accepted, sensitive=True)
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
            reviewed = entry["reviewed_at"]
            require(reviewed is None or valid_time(reviewed))
            if entry["source"] == "INITIAL":
                require(
                    entry["lenses"] == ["SELF"]
                    and entry["goal_tags"] == ["GENERAL"]
                    and entry["epistemic_status"] == "REMEMBERED"
                    and entry["refs"] == []
                )
            else:
                lenses = entry["lenses"]
                refs = entry["refs"]
                require(
                    entry["source"] in ("THINK", "DREAM")
                    and len(entry["text"]) <= 512
                    and isinstance(lenses, list)
                    and bool(lenses)
                    and all(lens in LENSES for lens in lenses)
                    and len(set(lenses)) == len(lenses)
                    and (entry["goal_tags"] == [] or entry["goal_tags"] == ["GENERAL"])
                    and entry["epistemic_status"] in EPISTEMIC
                    and isinstance(refs, list)
                    and len(refs) == 1
                    and (
                        (_think_reference(refs[0]) or (_question_reference(refs[0])
                         and lenses == ["WORLD"] and entry["epistemic_status"] != "OBSERVED"))
                        if entry["source"] == "THINK"
                        else reviewed is not None and _dream_reference(refs[0])
                        and entry["epistemic_status"] != "OBSERVED"
                    )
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
        return event

    def recent(self, limit=4, *, include=None):
        """Read from the bounded ledger; filters precede the result limit."""
        results = []
        for event in reversed(self.history):
            if event["event_type"] == "RUN_ENDED" and (include is None or include(event)):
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
        from .channels import channel_fields_valid
        channel_fields = {"channel_generation", "channel_kind", "channel_visibility"}
        current = None
        sessions = set()
        talk_progress = {}
        talk_requests = set()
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
            if kind in RELATIONSHIP_EVENTS:
                body = event["payload"]
                response = kind == "SPEECH_RESPONSE_OBSERVED"
                base = {"target", "speech_sequence", "frame_sequence", "route", "response_to"}
                # Older contact events deliberately omit text; accept them on
                # restore without turning the missing text into conversation.
                has_text = isinstance(body, dict) and "text" in body
                if response or has_text:
                    base.add("text")
                scope_fields = channel_fields | {"relationship_actor"}
                scoped = isinstance(body, dict) and set(body) - scope_fields == base | {"relationship", "reaction"}
                require(
                    event["source"] == "Perception" and isinstance(body, dict)
                    and channel_fields_valid(body)
                    and ("relationship_actor" not in body or scoped and type(body["relationship_actor"]) is str
                         and len(body["relationship_actor"]) == 64
                         and all(c in "0123456789abcdef" for c in body["relationship_actor"]))
                    and (scoped or (response or has_text) and set(body) - scope_fields == base)
                    and (not scoped or body["relationship"] is True
                         and (body["reaction"] is None or response and body["reaction"] in REACTIONS))
                    and all(nonempty(body[key]) and len(body[key]) <= 512
                            for key in ("target", "route") + (("text",) if response or has_text else ()))
                    and (valid_id(body["response_to"]) if response else body["response_to"] is None)
                    and all(type(body[key]) is int and body[key] >= 0
                            for key in ("speech_sequence", "frame_sequence")),
                    "invalid observed speech response",
                )
                continue
            if kind == "SPEECH_SENT":
                body = event["payload"]
                require(event["source"] == "Execution" and type(body) is dict
                        and channel_fields_valid(body)
                        and set(body) - channel_fields - {"relationship", "talk_episode", "segment_index", "audience_kind", "audience_members"}
                            == {"target", "route", "speech_sequence", "text", "request_id"}
                        and (set(body) & {"talk_episode", "segment_index", "audience_kind", "audience_members"}
                             in (set(), {"talk_episode", "segment_index", "audience_kind", "audience_members"}))
                        and ("talk_episode" not in body or (valid_id(body["talk_episode"])
                             and type(body["segment_index"]) is int and 1 <= body["segment_index"] <= 8
                             and type(body["audience_members"]) is list and len(body["audience_members"]) <= 8
                             and all(nonempty(actor) and len(actor) <= 512 for actor in body["audience_members"])
                             and len(set(body["audience_members"])) == len(body["audience_members"])
                             and ((body["audience_kind"] == "INDIVIDUAL" and body["audience_members"] == [body["target"]])
                                  or (body["audience_kind"] == "GROUP" and len(body["audience_members"]) >= 2
                                      and body["target"] == "talk:GROUP")
                                  or (body["audience_kind"] in ("ALL","SELF") and not body["audience_members"]
                                      and body["target"] == "talk:" + body["audience_kind"]))))
                        and ("relationship" not in body or body["relationship"] is True)
                        and all(nonempty(body[k]) and len(body[k]) <= 512
                                for k in ("target", "route", "text"))
                        and type(body["speech_sequence"]) is int and body["speech_sequence"] >= 0
                        and valid_id(body["request_id"]), "invalid delivered speech event")
                if "talk_episode" in body:
                    key = session, body["talk_episode"]
                    receipt = session, body["request_id"]
                    evidence = (body["target"], body["route"], body["speech_sequence"],
                                body["audience_kind"], tuple(body["audience_members"]), body.get("channel_generation"))
                    ordinal = body["segment_index"]
                    previous = talk_progress.get(key)
                    require(receipt not in talk_requests
                            and (previous == (ordinal - 1, evidence) if previous is not None
                                 else ordinal == 1 or discarded > 0),
                            "invalid TALK delivery progression")
                    talk_progress[key] = ordinal, evidence
                    talk_requests.add(receipt)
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
