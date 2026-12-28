"""Review repeated physical failures or unproductive exploration; no action authority."""

from dataclasses import dataclass, field

_FAILURES = frozenset((
    "DESTINATION_BLOCKED", "DESTINATION_NO_PROGRESS", "NO_OBSERVED_PROGRESS",
))
SEARCH_NO_PROGRESS = "SEARCH_REVISIT_NO_GOAL_PROGRESS"
PURPOSE_PROGRESS_STAGES = frozenset((
    "RESOURCE_NOT_OBSERVED", "RESOURCE_RECOGNIZED", "APPROACH_UNFINISHED",
    "APPROACH_REACHED", "ACQUIRED", "GOAL_MET",
))
_MAX_STRATEGIES = 64
_PAIR_WINDOW = 128
_EVIDENCE_TTL = 64


@dataclass(frozen=True)
class Purpose:
    goal_id: str
    episode: int
    items: tuple[str, ...]
    minimum: int
    before_count: int
    method: str


@dataclass(frozen=True)
class Strategy:
    self_id: str
    session_id: str
    body_generation: int
    world_scope: tuple[str, int]
    goal_id: str
    skill: str
    recipe: tuple[int | str, ...]
    purposes: tuple[Purpose, ...] = field(default=(), compare=False)

    @property
    def scope(self) -> tuple[str, str, int, tuple[str, int]]:
        return self.self_id, self.session_id, self.body_generation, self.world_scope

    def __post_init__(self):
        if (
            not all(_text(v) for v in (self.self_id, self.session_id, self.goal_id, self.skill))
            or type(self.body_generation) is not int or self.body_generation < 0
            or type(self.world_scope) is not tuple or len(self.world_scope) != 2
            or not _text(self.world_scope[0]) or type(self.world_scope[1]) is not int
            or self.world_scope[1] < 0
            or type(self.recipe) is not tuple or not 1 <= len(self.recipe) <= 8
            or not all(type(x) is int and -2**53 < x < 2**53 or _text(x) for x in self.recipe)
        ):
            raise ValueError("invalid strategy")


def _text(value):
    return type(value) is str and 0 < len(value) <= 128 and value.isprintable()


@dataclass(frozen=True)
class _Failure:
    sequence: int
    reason: str
    stage: str | None = None
    outcome: str | None = None


@dataclass(frozen=True)
class FailureEvidence:
    strategy: Strategy
    first: _Failure
    second: _Failure

    @property
    def search_stalled(self):
        return self.strategy.recipe[0] == "purpose" or self.first.reason == self.second.reason == SEARCH_NO_PROGRESS

    def view(self):
        if self.strategy.recipe[0] == "purpose":
            return {
                "skill": self.strategy.skill,
                "goal_id": self.strategy.goal_id,
                "purpose_progress_review": True,
                "unproductive_searches": [
                    {"sequence": row.sequence, "reason": row.reason, "outcome": row.outcome,
                     "stage": row.stage} for row in (self.first, self.second)
                ],
            }
        return {
            "skill": self.strategy.skill,
            ("unproductive_searches" if self.search_stalled else "failures"): [
                {"sequence": item.sequence, "reason": item.reason}
                for item in (self.first, self.second)
            ],
        }


@dataclass
class _Track:
    first: _Failure | None = None
    evidence: FailureEvidence | None = None
    reviewed: bool = False


class FailureReview:
    def __init__(self):
        self.clear()

    def clear(self):
        """Call on the authoritative scope transition, not an unverified terminal."""
        self._scope = None
        self._latest_sequence = -1
        self._runs: dict[str, None] = {}
        self._purpose_runs: dict[tuple[str, Strategy], None] = {}
        self._tracks: dict[Strategy, _Track] = {}

    def complete(self, strategy, sequence, run_id, proof, outcome, reason, *, search_stalled=False):
        if (
            type(strategy) is not Strategy or strategy.skill != "MOVE"
            or type(sequence) is not int or not 0 <= sequence < 2**53
            or sequence <= self._latest_sequence or not _text(run_id)
            or run_id in self._runs
            or self._scope is not None and self._scope != strategy.scope
        ):
            return None
        if outcome not in ("SUCCESS", "FAILED", "UNKNOWN"):
            return None  # A selection, DEFER, or no terminal is not a run outcome.
        # Physical success remains success in Continuity. A confirmed revisit
        # can separately leave the same purpose unmet, using explicit evidence
        # from the caller rather than pretending that MOVE failed.
        unproductive = (
            proof is True and search_stalled is True and outcome == "SUCCESS"
            and reason == "DESTINATION_ARRIVED" and strategy.recipe[0] == "frontier"
        )
        physical_failure = proof is True and outcome == "FAILED" and reason in _FAILURES
        if self._scope is None:
            if not (physical_failure or unproductive):
                return None
            self._scope = strategy.scope
        self._latest_sequence = sequence
        self._runs[run_id] = None
        if len(self._runs) > _MAX_STRATEGIES:
            del self._runs[next(iter(self._runs))]
        if not (physical_failure or unproductive):
            # Do not form a chain across a genuinely productive success or unclear run.
            self._tracks.pop(strategy, None)
            return None
        if strategy not in self._tracks:
            if len(self._tracks) >= _MAX_STRATEGIES:
                del self._tracks[next(iter(self._tracks))]
            self._tracks[strategy] = _Track()
        track = self._tracks[strategy]
        if track.evidence is not None:
            # A reviewed repeated search is retired for this exact motive and
            # evidence, not for another Goal/route. A new material premise has
            # a different strategy key. Physical failure behavior is unchanged.
            if unproductive and track.evidence.search_stalled:
                return None
            if not unproductive and not track.evidence.search_stalled and (
                sequence - track.evidence.second.sequence <= _EVIDENCE_TTL
            ):
                return None
            track.evidence = None
            track.reviewed = False
        current = _Failure(sequence, SEARCH_NO_PROGRESS if unproductive else reason)
        if (track.first is None
                or (track.first.reason == SEARCH_NO_PROGRESS) != unproductive
                or not unproductive and sequence - track.first.sequence > _PAIR_WINDOW):
            track.first = current
            return None
        track.evidence = FailureEvidence(strategy, track.first, current)
        track.first = None
        return track.evidence

    def complete_purpose(self, strategy, sequence, run_id, *, stage, outcome, reason):
        """Matched purpose observations are not assertions of physical failure."""
        ranks = {"RESOURCE_NOT_OBSERVED": 0, "RESOURCE_RECOGNIZED": 1,
                 "APPROACH_UNFINISHED": 1, "APPROACH_REACHED": 2}
        if (type(strategy) is not Strategy or strategy.recipe[0] != "purpose"
                or type(sequence) is not int or not 0 <= sequence < 2**53 or not _text(run_id)
                or self._scope is not None and self._scope != strategy.scope
                or stage not in PURPOSE_PROGRESS_STAGES
                or (run_id, strategy) in self._purpose_runs):
            return None
        # The caller has independently witnessed a current acquisition;
        # do not make a review of an already progressed purpose.
        if stage in {"ACQUIRED", "GOAL_MET"}:
            self._tracks.pop(strategy, None)
            return None
        if (outcome, reason) not in {("SUCCESS", "DESTINATION_ARRIVED"), ("UNKNOWN", "DESTINATION_LIMIT"),
                                         ("UNKNOWN", "DESTINATION_TARGET_LOST")}:
            return None
        if outcome == "UNKNOWN" and stage != "APPROACH_UNFINISHED":
            return None
        self._scope = strategy.scope
        self._purpose_runs[run_id, strategy] = None
        if len(self._purpose_runs) > _MAX_STRATEGIES:
            del self._purpose_runs[next(iter(self._purpose_runs))]
        if strategy not in self._tracks:
            if len(self._tracks) >= _MAX_STRATEGIES:
                del self._tracks[next(iter(self._tracks))]
            self._tracks[strategy] = _Track()
        track = self._tracks[strategy]
        prior = track.evidence.second if track.evidence is not None else track.first
        if prior is not None and sequence <= prior.sequence:
            return None
        current = _Failure(sequence, reason, stage, outcome)
        if prior is None or ranks[stage] > ranks[prior.stage]:
            track.first = current
            track.evidence = None
            track.reviewed = False
            return None
        if track.evidence is not None:
            return None  # One review per unchanged purpose and attained stage.
        track.evidence = FailureEvidence(strategy, prior, current)
        track.first = None
        return track.evidence

    def matches(self, evidence, sequence, scope):
        if (
            type(evidence) is not FailureEvidence or type(sequence) is not int
            or scope != self._scope or scope != evidence.strategy.scope
            or sequence < evidence.second.sequence
            or evidence.strategy.recipe[0] != "purpose" and sequence - evidence.second.sequence > _EVIDENCE_TTL
        ):
            return False
        track = self._tracks.get(evidence.strategy)
        return track is not None and not track.reviewed and track.evidence == evidence

    def pending_purposes(self):
        """Unconsumed bounded evidence; caller validates current motive/scope."""
        return tuple(track.evidence for strategy, track in self._tracks.items()
                     if strategy.recipe[0] == "purpose" and track.evidence is not None and not track.reviewed)

    def search_exhausted(self, strategy):
        track = self._tracks.get(strategy)
        return (
            strategy is not None and strategy.scope == self._scope and track is not None
            and track.evidence is not None and track.evidence.search_stalled
        )

    def interrupt(self, strategy):
        if type(strategy) is Strategy and strategy.scope == self._scope:
            self._tracks.pop(strategy, None)

    def consume(self, evidence):
        if type(evidence) is not FailureEvidence:
            return False
        track = self._tracks.get(evidence.strategy)
        if track is None or track.evidence != evidence:
            return False
        if evidence.search_stalled:
            if track.reviewed:
                return False
            track.reviewed = True
        else:
            # A later concern requires two more independently witnessed runs.
            del self._tracks[evidence.strategy]
        return True
