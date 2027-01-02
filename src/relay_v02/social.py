"""SC12 Social: an endogenous advisory from observed company, never a reply."""

from .chat import SpeechBinding
from .decision import CHAT_GOAL, Goal
from .talk import TalkTarget, Topic

SOCIAL_GOAL = "social:SEEK_COMPANY:nearby"


class SocialSchema:
    def __init__(self, replace_goal, *, speaking_route=None, notify=lambda: None,
                 talk_strength=lambda _binding, strength: strength):
        self._replace_goal = replace_goal
        self._speaking_route = speaking_route
        self._notify = notify
        self._talk_strength = talk_strength
        self._present = False

    def observe(self, frame):
        opening = frame.speaking_opportunity
        if opening is not None and opening.route == self._speaking_route:
            if opening.audiences:
                for audience in opening.audiences:
                    target = TalkTarget(Topic("OPEN"), audience, opening.route)
                    binding = SpeechBinding(frame.session_id, opening, target)
                    strength = self._talk_strength(binding, 0.12 if audience.actors else 0.1)
                    self._replace_goal(Goal(target.key(opening.sequence), strength,
                        "自分から話したい", frame.sequence, binding))
            else:
                self._replace_goal(Goal(
                    CHAT_GOAL, 0.1, "自分から交流したい", frame.sequence,
                    SpeechBinding(frame.session_id, opening),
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
