"""An owner-supplied audience boundary, not a learned understanding or identity."""
import json
from dataclasses import dataclass
from hashlib import sha256
from re import fullmatch

from .state import nonempty, valid_id

MAX_SHARED_EXPERIENCES = 32


def _valid_refs(refs, valid):
    try:
        return (type(refs) is tuple and len(refs) <= MAX_SHARED_EXPERIENCES
                and all(type(ref) is str and valid(ref) for ref in refs)
                and len(set(refs)) == len(refs))
    except ValueError:
        return False


def grant_digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _valid_state_refs(refs, valid):
    try:
        return (type(refs) is tuple and len(refs) <= MAX_SHARED_EXPERIENCES
                and all(type(row) is tuple and len(row) == 2 and type(row[0]) is str
                        and valid(row[0]) and type(row[1]) is str
                        and fullmatch(r"[a-f0-9]{64}", row[1]) is not None for row in refs)
                and len({row[0] for row in refs}) == len(refs))
    except ValueError:
        return False


@dataclass(frozen=True)
class SharedContext:
    """Exact grants for one Self's Soul and individual observed experience events.

    No free-form summaries, automatic inheritance, or approval inferred from
    dialogue. A changed Soul needs a fresh grant. The caller owns this policy;
    the audience can neither supply nor modify it.
    """

    self_id: str
    soul_version: str
    experience_refs: tuple[tuple[str, str], ...] = ()
    # Explicit owner permission to give this audience the current speaker's
    # bounded contact summary. Never raw historical messages or other viewers.
    relationship_scope: str | None = None
    # Explicit owner grants; the viewer/model cannot request grants.
    knowledge_refs: tuple[str, ...] = ()
    understanding_refs: tuple[tuple[str, str], ...] = ()
    will_refs: tuple[tuple[str, str], ...] = ()
    # Existing measured-action grants did not include timestamps/levels.
    # Explicitly authorize these details on the granted experience set.
    experience_context: bool = False
    live_activity: bool = False  # Optional current, bounded on-stream bodily facts, not memory.
    # Separate explicit owner opt-in for bounded completed physical outcomes
    # in this running session; no speech, other sessions, or inferred facts.
    session_experiences: bool = False

    def __post_init__(self):
        if (not valid_id(self.self_id) or type(self.soul_version) is not str
                or fullmatch(r"[0-9a-f]{64}", self.soul_version) is None
                or (self.relationship_scope is not None and
                    (not nonempty(self.relationship_scope) or len(self.relationship_scope) > 512))
                or type(self.experience_refs) is not tuple
                or len(self.experience_refs) > MAX_SHARED_EXPERIENCES
                or any(type(ref) is not tuple or len(ref) != 2
                       or not all(valid_id(value) for value in ref)
                       for ref in self.experience_refs)
                or len(set(self.experience_refs)) != len(self.experience_refs)
                or type(self.experience_context) is not bool or type(self.live_activity) is not bool
                or type(self.session_experiences) is not bool
                or not _valid_refs(self.knowledge_refs, lambda value:
                                   fullmatch(r"external:[a-f0-9]{64}", value) is not None)
                or not _valid_state_refs(self.understanding_refs, valid_id)
                or not _valid_state_refs(self.will_refs, lambda value:
                                   fullmatch(r"lg:[1-9][0-9]{0,11}", value) is not None)):
            raise ValueError("invalid disclosure grant")

    def validate(self, individual):
        if (individual.self_id, individual.soul.version) != (self.self_id, self.soul_version):
            raise ValueError("Soul disclosure is not authorized for this Self/version")
