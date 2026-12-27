"""SC12 Social: an endogenous advisory from observed company, never a reply."""

from .decision import Goal

SOCIAL_GOAL = "social:SEEK_COMPANY:nearby"


class SocialSchema:
    def __init__(self, replace_goal):
        self._replace_goal = replace_goal
        self._present = False

    def observe(self, frame):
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
