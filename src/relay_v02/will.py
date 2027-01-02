"""Will Schema: recurrent experience can motivate ordinary self-reflection.

No purpose category, Skill mapping, planner, clock, or persistent second store.
"""
from dataclasses import dataclass

from .goal_conditions import channel_scope
from .observations import LIMITS
from .recent import remember_recent

WILL_GOAL = "will:CONSIDER_FUTURE:self"


@dataclass(frozen=True)
class WillEvidence:
    kind: str
    subject: str
    outcome: str
    count: int
    sequence: int

    def view(self):
        return dict(kind=self.kind, subject=self.subject, outcome=self.outcome,
                    count=self.count, sequence=self.sequence)


class WillSchema:
    def __init__(self):
        self.scope = None
        self.reset()
        self.revision = 0

    def reset(self):
        self._active = {}
        self._counts = {}
        self._pending = None
        self._events = {}
        self._covered = {}
        self._reviewed = {}
        self._episodes = {}
        self._types = {}
        self._last_frame = -1

    def bind(self, scope):
        if self.scope != scope:
            self.scope = scope
            self.reset()
            self.revision += 1

    def _experience(self, key, sequence):
        # Reopening requires distinct episodes, not the same high-frequency
        # Perception. Diminishing recurrence prevents endless same-topic THINK.
        count = self._counts.get(key, 0) + 1
        remember_recent(self._counts, key, count, 128)
        # Two recurring unmet needs/failures are sufficient. Successful
        # routine work needs a stronger repeated-interest signal, otherwise
        # two ordinary actions can make an unrelated duplicate review.
        minimum = 4 if key[0] == "ACTION" and key[2].endswith(":SUCCESS") else 2
        if count >= minimum and count & (count-1) == 0:
            self._pending = WillEvidence(*key, count, sequence)
            self.revision += 1

    def observe(self, frame, scope, *, observe_possibilities=False):
        if frame.body_change is not None:
            self.bind(None)
            return
        if scope is None:
            # Missing spatial qualification is not an observed transition.
            # Retain previous episode facts without making new ones.
            return
        self.bind(scope)
        if frame.sequence <= self._last_frame:
            return
        self._last_frame = frame.sequence
        if channel_scope(scope):
            return  # New channel stimuli are typed qualified offers or actual sends.
        # A distinct deprivation followed by positive relief is an episode;
        # unknown observations and continuously unchanged pressure are not.
        for fact in frame.percepts:
            if fact.type not in ("BodyHunger", "BodyHealth") or fact.subject != "self":
                continue
            value = fact.value
            if type(value) is not int:
                continue
            if value <= LIMITS[fact.type] * .75:
                if not self._active.get(fact.type):
                    self._active[fact.type] = True
                    self._experience(("NEED", fact.type, "RECURRED"), frame.sequence)
            elif value >= LIMITS[fact.type] * .90:
                self._active[fact.type] = False
        if observe_possibilities:
            self.observe_possibilities(frame)

    def observe_possibilities(self, frame):
        # Positive, coarse types rather than coordinates or a new tick.
        # Only used while an actual method-less Will is held.
        items = {("entity", kind) for kind in frame.observed_entity_kinds}
        if frame.observed_objects is not None:
            items.update(("block", row.block) for row in frame.observed_objects.blocks)
        items.update(("inventory", f.subject, f.value) for f in frame.percepts
                     if f.type == "Inventory" and type(f.value) is int and f.value > 0)
        novel = items - self._types.keys()
        # Bounded relevance history: old facts may be rediscovered, but
        # a stable sample never creates repeated evidence by itself.
        for item in sorted(items):
            remember_recent(self._types, item, True, max(4096, len(items)))
        if novel:
            self.revision += 1

    def observe_channel_possibilities(self, conditions):
        # A different surface phrase from the same audience is not a new
        # means. Actual distinct delivered episodes are handled separately.
        novel = {("talk", c.audience_kind, c.members) for c in conditions} - self._types.keys()
        for item in sorted(novel):
            remember_recent(self._types, item, True, 4096)
        if novel:
            self.revision += 1

    def note_delivery(self, episode, sequence, scope):
        if (not channel_scope(scope) or self.scope != scope or type(episode) is not str
                or not episode or episode in self._events or type(sequence) is not int):
            return
        remember_recent(self._events, episode, True, 256)
        self._experience(("ACTION", "communication:talk", "TALK:SUCCESS"), sequence)

    def note_terminal(self, goal_id, operation, outcome, run_id, sequence, scope):
        if (scope is None or scope != self.scope or not goal_id or goal_id.startswith("long_goal:")
                or operation in ("THINK", "CHAT") or type(sequence) is not int
                or outcome not in ("SUCCESS", "FAILED") or run_id in self._events):
            return
        remember_recent(self._events, run_id, True, 256)
        event = goal_id[:128], sequence
        if event in self._covered:
            return
        # Same motive, distinct settled episodes; no inference of an ultimate
        # achievement or physical permission. Keep operation+outcome visible.
        key = "ACTION", event[0], operation+":"+outcome
        remember_recent(self._episodes, event, key, 256)
        self._experience(key, sequence)

    def cover_review(self, evidence):
        """Remove exact terminal evidence already represented by ordinary review.

        A failed tactic/inverse effect and a future purpose are different
        desires. Only shared actual evidence is covered; unrelated repeated
        needs or successful interests are untouched.
        """
        if evidence.reversal is not None:
            covered = {(p.goal_id[:128], p.effect.after_sequence) for p in evidence.reversal}
        else:
            covered = {(evidence.strategy.goal_id[:128], row.sequence) for row in (evidence.first, evidence.second)}
        for event in covered:
            remember_recent(self._covered, event, True, 256)
            key = self._episodes.pop(event, None)
            if key in self._counts:
                self._counts[key] = max(0, self._counts[key]-1)
        pending = self._pending
        if pending is not None and pending.kind == "ACTION" and (pending.subject, pending.sequence) in covered:
            self._pending = None
        return covered

    def note_reviewed(self, evidence, scope):
        """One successfully considered tactical review is a higher-level episode.

        Exact raw outcomes are already covered by that review. A subsequent
        distinct reviewed episode may now motivate a future purpose without
        repeatedly asking about the very same physical evidence.
        """
        strategy = evidence.strategy
        if (scope is None or scope != self.scope
                or (strategy.session_id, strategy.body_generation, *strategy.world_scope) != scope):
            return
        identity = strategy.goal_id, evidence.first.sequence, evidence.second.sequence
        if identity in self._reviewed:
            return
        remember_recent(self._reviewed, identity, True, 128)
        self._experience(("REVIEW", strategy.goal_id[:128], strategy.skill+":REVIEWED"),
                         evidence.second.sequence)

    def take(self):
        evidence, self._pending = self._pending, None
        return evidence
