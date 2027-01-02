"""Review repeated physical failures or unproductive exploration; no action authority."""

from dataclasses import dataclass, field

from .experience_confidence import OBSERVED_HALF_LIFE_MS, decayed_weight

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
class EffectContext:
    # Positive local observations only. A missing sample is not a changed
    # material fact. In particular, exclude the edited cell itself.
    position: tuple[int, int, int] | None
    equipment: tuple | None
    neighbors: tuple[tuple[tuple[int, int, int], str], ...] = ()

    def agrees(self, other):
        return ((self.position is None or other.position is None or self.position == other.position)
                and (self.equipment is None or other.equipment is None or self.equipment == other.equipment)
                and all(dict(other.neighbors).get(cell, kind) == kind for cell, kind in self.neighbors))


@dataclass(frozen=True)
class ObservedEffect:
    """One independently corroborated transition at an exact, scoped location."""
    scope: tuple[str, str, int, tuple[str, int]]
    cell: tuple[int, int, int]
    operation: str
    target: str
    before: str
    after: str
    before_sequence: int
    after_sequence: int
    observed_at: int
    context: EffectContext

    def inverse(self, other):
        return ((self.scope, self.cell, self.before, self.after) ==
                (other.scope, other.cell, other.after, other.before)
                and self.context.agrees(other.context))


@dataclass(frozen=True)
class EffectPractice:
    effect: ObservedEffect
    goal_id: str
    motive: tuple

    def repeats(self, other):
        return (self.motive == other.motive
                and (self.effect.before, self.effect.after) == (other.effect.before, other.effect.after)
                and self.effect.context.agrees(other.effect.context))


@dataclass
class _EffectTrack:
    last: EffectPractice
    previous: EffectPractice | None = None
    evidence: 'FailureEvidence | None' = None
    weight: float = 0.
    reviewed: bool = False

    def confidence(self, observed_at):
        if type(observed_at) is not int or observed_at < self.last.effect.observed_at:
            return 0.
        return decayed_weight(self.weight, observed_at - self.last.effect.observed_at,
                              half_life_ms=OBSERVED_HALF_LIFE_MS)


@dataclass(frozen=True)
class FailureEvidence:
    strategy: Strategy
    first: _Failure
    second: _Failure
    reversal: tuple[EffectPractice, EffectPractice] | None = None

    @property
    def search_stalled(self):
        return self.strategy.recipe[0] == "purpose" or self.first.reason == self.second.reason == SEARCH_NO_PROGRESS

    def view(self):
        if self.reversal is not None:
            first, second = self.reversal
            return {"repeated_effect_reversal": {
                "cell": list(second.effect.cell),
                "observed_reversal_count_at_formation": 2,
                "effects": [{"operation": p.effect.operation, "goal_id": p.goal_id,
                             "before": p.effect.before, "after": p.effect.after,
                             "sequence": p.effect.after_sequence} for p in (first, second)],
                "assessment": "SUCCESSFUL_INVERSE_EFFECTS_NO_PERSISTENT_CELL_CHANGE",
            }}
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
        self._effects: dict[tuple, _EffectTrack] = {}
        self._effect_sequence = -1

    def complete(self, strategy, sequence, run_id, proof, outcome, reason, *, search_stalled=False,
                 physical_failure=None):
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
        physical_failure = (proof is True and outcome == "FAILED" and reason in _FAILURES
                            and physical_failure is not False)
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

    def complete_effect(self, effect, goal_id, motive):
        """Observe a state cycle, not a failed Skill or a future prohibition.

        Two successive inverse transitions (three independent writes) are
        necessary. Opposite motives may alternate; the repeated *direction's*
        motive and current contextual evidence must still agree.
        """
        if (type(effect) is not ObservedEffect or type(effect.context) is not EffectContext
                or not _text(goal_id) or type(motive) is not tuple
                or not 0 <= effect.before_sequence < effect.after_sequence < 2**53
                or not effect.after_sequence > self._effect_sequence
                or effect.before == effect.after or not _text(effect.before) or not _text(effect.after)
                or type(effect.observed_at) is not int
                or self._scope is not None and effect.scope != self._scope):
            return None
        self._scope = effect.scope
        self._effect_sequence = effect.after_sequence
        key = (effect.scope, effect.cell)
        practice = EffectPractice(effect, goal_id, motive)
        track = self._effects.pop(key, None)
        if len(self._effects) >= _MAX_STRATEGIES:
            self._effects.pop(next(iter(self._effects)))
        if (track is None or not effect.inverse(track.last.effect)
                or effect.observed_at < track.last.effect.observed_at
                or (track.evidence is None and decayed_weight(1., effect.observed_at - track.last.effect.observed_at,
                                  half_life_ms=OBSERVED_HALF_LIFE_MS) <= .5)
                or (track.evidence is not None and track.confidence(effect.observed_at) <= .5)):
            self._effects[key] = _EffectTrack(practice)
            return None
        if track.previous is None:
            self._effects[key] = _EffectTrack(practice, track.last)
            return None
        if not practice.repeats(track.previous):
            # A genuinely different direction-specific motive/context breaks
            # the old cycle. The latest two effects are still observations.
            self._effects[key] = _EffectTrack(practice, track.last)
            return None
        recent = track.confidence(effect.observed_at)
        if track.evidence is None or recent <= .5:
            strategy = Strategy(*effect.scope, goal_id, effect.operation,
                                ("effect", *effect.cell, effect.before, effect.after))
            evidence = FailureEvidence(strategy,
                _Failure(track.last.effect.after_sequence, "OBSERVED_STATE_REVERSAL", outcome="SUCCESS"),
                _Failure(effect.after_sequence, "OBSERVED_STATE_REVERSAL", outcome="SUCCESS"),
                reversal=(track.last, practice))
            self._effects[key] = _EffectTrack(practice, track.last, evidence, 1.)
            return evidence
        # Further independent repetitions reinforce the same evidence, not a
        # new question or a renewed physical binding.
        self._effects[key] = _EffectTrack(practice, track.last, track.evidence,
                                           min(8., recent + 1.), track.reviewed)
        return None

    def reversal_cells(self, scope, target):
        """Previously measured ref-to-cell matches, never current authority."""
        return tuple(cell for (s, cell), track in self._effects.items() if s == scope and
                     track.evidence is not None and any(p is not None and p.effect.target == target
                     for p in (track.last, track.previous)))

    def reversal_weight(self, scope, cell, before, after, motive, context, observed_at):
        track = self._effects.get((scope, cell))
        if track is None or track.evidence is None:
            return 0.
        # The current candidate must actually be able to undo the last effect,
        # under the same purpose as the prior execution of this direction.
        former, last = track.previous, track.last
        if (former is None or (last.effect.after, last.effect.before) != (before, after)
                or (former.effect.before, former.effect.after) != (before, after)
                or former.motive != motive or not former.effect.context.agrees(context)
                or not last.effect.context.agrees(context)):
            return 0.
        weight = track.confidence(observed_at)
        return weight if weight > .5 else 0.

    def pending_effects(self):
        return tuple(track.evidence for track in self._effects.values()
                     if track.evidence is not None and not track.reviewed)

    def effect_progress(self, scope, goal_id, position):
        """Independent achieved other purposes can justify reuse/removal.

        Not called on LOOK, UNKNOWN or merely proposed execution. A genuine
        successful other purpose at the edited site interrupts a suspected
        purposeless cycle; an unrelated distant success does not.
        """
        for key, track in tuple(self._effects.items()):
            if (key[0] == scope and position is not None
                    and track.last.effect.context.position == position and goal_id not in {p.goal_id for p in
                    (track.last, track.previous) if p is not None}):
                del self._effects[key]

    def matches(self, evidence, sequence, scope, *, observed_at=None):
        if type(evidence) is FailureEvidence and evidence.reversal is not None:
            track = self._effects.get((scope, evidence.reversal[-1].effect.cell))
            return (scope == evidence.strategy.scope and type(sequence) is int
                    and sequence >= evidence.second.sequence and track is not None
                    and track.evidence == evidence and not track.reviewed
                    and track.confidence(observed_at) > .5)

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
        if evidence.reversal is not None:
            track = self._effects.get((evidence.strategy.scope, evidence.reversal[-1].effect.cell))
            if track is None or track.evidence != evidence or track.reviewed:
                return False
            track.reviewed = True
            return True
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
