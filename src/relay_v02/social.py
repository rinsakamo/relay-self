"""SC12 Social: an endogenous advisory from observed company, never a reply."""

from .chat import SpeechBinding
from .schema import CHAT_GOAL, Goal
from .talk import TalkTarget, Topic

SOCIAL_GOAL = "social:SEEK_COMPANY:nearby"


class SocialSchema:
    def __init__(self, replace_goal, *, speaking_route=None, notify=lambda: None,
                 talk_strength=lambda _binding, strength: strength,
                 speech_binding=lambda frame, speech, target=None: SpeechBinding(frame.session_id, speech, target),
                 speech_target=lambda _frame, opening, audience: TalkTarget(opening.topic, audience, opening.route)):
        self._replace_goal = replace_goal
        self._speaking_route = speaking_route
        self._notify = notify
        self._talk_strength = talk_strength
        self._speech_binding = speech_binding
        self._speech_target = speech_target
        self._present = False
        self._topic_snapshot = None
        self._topic_scope = None
        self._resume_topic = None

    def pause_topic(self, binding, epoch, sequence):
        # No source text, delivery grant or Run survives this advisory.
        # A new current floor and L1 decision are required for a new speech.
        target = binding.talk
        if target is not None and target.route == self._speaking_route:
            self._resume_topic = (binding.session_id, epoch, sequence, target)

    def observe_topic(self, *, session_id, epoch, sequence, safe, live, open_topic):
        """Positive new public observations, not periodic narration/old replay."""
        if self._topic_scope != (session_id, epoch):
            self._topic_scope = session_id, epoch
            self._topic_snapshot = None
        if self._resume_topic is not None:
            session, previous_epoch, previous_sequence, target = self._resume_topic
            if (session, previous_epoch) != (session_id, epoch):
                self._resume_topic = None
            elif sequence > previous_sequence and safe:
                self._resume_topic = None
                open_topic(target.topic, resume=target)
                # The interruption supplies the motive; don't also open a
                # second floor for the same observation.
                self._topic_snapshot = live
                return
        prior, self._topic_snapshot = self._topic_snapshot, live
        if not safe or prior is None or live is None or not prior.body_available or not live.body_available:
            return
        old = dict(prior.observed)
        changes = tuple(name for name, value in live.observed
                        if name in old and old[name] != value)
        if changes:
            # Only existing positive shareable aggregate fields are eligible.
            # No action outcome/private Goal or current fact from a past frame.
            open_topic(Topic("SURFACE", changes))

    def observe_outcome(self, *, session_id, epoch, operation, safe, open_topic):
        prior = self._topic_snapshot
        if (safe and self._topic_scope == (session_id, epoch) and prior is not None
                and prior.body_available and operation in prior.operation_pending):
            # An observed terminal can stimulate an ordinary remark about an
            # already-shareable activity. The outcome, Goal, targets and
            # historical details are NOT part of the new floor or grant.
            open_topic(Topic("SURFACE", (operation,)))

    def observe(self, frame):
        opening = frame.speaking_opportunity
        if opening is not None and opening.route == self._speaking_route:
            if opening.audiences:
                for audience in opening.audiences:
                    target = self._speech_target(frame, opening, audience)
                    binding = self._speech_binding(frame, opening, target)
                    strength = self._talk_strength(binding, 0.12 if audience.actors else 0.1)
                    self._replace_goal(Goal(target.key(opening.sequence), strength,
                        "自分から話したい", frame.sequence, binding))
            else:
                self._replace_goal(Goal(
                    CHAT_GOAL, 0.1, "自分から交流したい", frame.sequence,
                    self._speech_binding(frame, opening),
                ))
            self._notify()
        present = False if frame.body_change == "DIED" else frame.observed_player_presence
        # UNKNOWN is neither absence nor a new encounter. Retain the current
        # concern without addressing anyone, scheduling work, or waking L1.
        if present is None or self._present == present:
            return
        self._present = present
        self._replace_goal(Goal(
            SOCIAL_GOAL, 0.1 if present else 0.0, "他者と関わりたい", frame.sequence,
            advisory=True,
        ))
