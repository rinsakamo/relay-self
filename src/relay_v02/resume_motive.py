"""Volatile one-shot motive for a fresh ordinary candidate, never a grant."""

from dataclasses import dataclass

from .recent import remember_recent

_RESUME_MAX_AGE = 256
_MAX_BURNED = 64


@dataclass(frozen=True)
class ResumeTarget:
    self_id: str
    session_id: str
    body_epoch: int
    world_scope: tuple[str, int]
    goal_id: str
    skill_id: str
    cell: tuple[int, int, int]
    observed_block: str = ""

    @property
    def scope(self):
        return self.self_id, self.session_id, self.body_epoch, self.world_scope


class ResumeBook:
    """The caller must provide typed threat cancellation and current capability."""

    def __init__(self):
        self._pending: tuple[ResumeTarget, int] | None = None
        self._burned: dict[ResumeTarget, None] = {}
        self._scope = None

    @property
    def pending(self):
        return self._pending[0] if self._pending else None

    def pause(self, target: ResumeTarget, sequence: int) -> bool:
        if type(target) is not ResumeTarget or type(sequence) is not int or sequence < 1:
            return False
        if self._scope != target.scope:
            self.clear()
            self._scope = target.scope
        if target in self._burned:
            # The same positive recent interruption cannot reopen its motive.
            remember_recent(self._burned, target, None, _MAX_BURNED)
            return False
        remember_recent(self._burned, target, None, _MAX_BURNED)
        self._pending = (target, sequence)
        return True

    def match(self, target: ResumeTarget, sequence: int, danger_cleared: bool) -> bool:
        if self._pending is None or type(sequence) is not int:
            return False
        self.expire(sequence)
        if self._pending is None:
            return False
        pending, paused_at = self._pending
        return danger_cleared is True and sequence > paused_at and type(target) is ResumeTarget and pending == target

    def expire(self, sequence: int) -> None:
        if self._pending is not None and sequence - self._pending[1] > _RESUME_MAX_AGE:
            self.consume()

    def consume(self) -> None:
        self._pending = None

    def clear(self) -> None:
        self.consume()
        self._burned.clear()
        self._scope = None
