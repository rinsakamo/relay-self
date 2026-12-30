"""Explicit, session-fixed DEV bounds from observed SELECT and THINK samples."""

from dataclasses import dataclass
from enum import StrEnum
from math import isfinite
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .profile import Measurements


THINK_DEV_TOKENS = 256
STRUCTURED_QUESTION_TOKENS = 512
STRUCTURED_QUESTION_SECONDS = 20


class ThinkInputBudget(ValueError):
    """A live L2 input cannot fit its local character ceiling."""


class QuestionDepth(StrEnum):
    LOW = "low"
    MID = "mid"
    HIGH = "high"

    @property
    def limits(self):
        # Provisional DEV ceilings: hypotheses, generated tokens, total inference seconds.
        return {self.LOW: (1, THINK_DEV_TOKENS, 12), self.MID: (2, THINK_DEV_TOKENS, 12),
                self.HIGH: (3, THINK_DEV_TOKENS, 20)}[self]

    @property
    def max_hypotheses(self):
        return self.limits[0]

    def output_limits(self, *, structured=False):
        """Reserve a longer envelope for a typed Will creation/review."""
        _, tokens, seconds = self.limits
        if structured:
            return STRUCTURED_QUESTION_TOKENS, STRUCTURED_QUESTION_SECONDS
        return tokens, seconds


@dataclass(frozen=True)
class RequestBudget:
    max_input_chars: int
    max_output_tokens: int
    max_inference_time: float

    def __post_init__(self):
        if (
            type(self.max_input_chars) is not int
            or self.max_input_chars <= 0
            or type(self.max_output_tokens) is not int
            or self.max_output_tokens <= 0
            or type(self.max_inference_time) not in (int, float)
            or not isfinite(self.max_inference_time)
            or self.max_inference_time <= 0
        ):
            raise ValueError("invalid request budget")

    def for_question(self, depth: QuestionDepth, *, structured=False) -> "RequestBudget":
        tokens, seconds = depth.output_limits(structured=structured)
        return RequestBudget(
            self.max_input_chars, min(tokens, self.max_output_tokens),
            min(seconds, self.max_inference_time),
        )


@dataclass(frozen=True)
class CognitionBudgets:
    select: RequestBudget
    think: RequestBudget
    question: RequestBudget | None = None
    structured_question: RequestBudget | None = None

    @property
    def question_limit(self) -> RequestBudget:
        return self.question if self.question is not None else self.think

    def question_bound(self, *, structured=False) -> RequestBudget:
        if structured and self.structured_question is not None:
            return self.structured_question
        return self.question_limit

    def __post_init__(self):
        if self.select.max_output_tokens != 1:
            raise ValueError("generated SELECT requires exactly one output token")


@dataclass(frozen=True)
class BudgetTargets:
    """Operator-selected latency aims and THINK output reservation, not defaults."""

    select_seconds: float
    think_seconds: float
    think_output_tokens: int

    def __post_init__(self):
        try:
            RequestBudget(1, 1, self.select_seconds)
            RequestBudget(1, self.think_output_tokens, self.think_seconds)
        except (OverflowError, ValueError) as exc:
            raise ValueError("invalid llama_cpp.budget targets") from exc

    def resolve(self, measured: "Measurements") -> CognitionBudgets:
        return derive_observed_budgets(
            measured,
            select_seconds=self.select_seconds,
            think_seconds=self.think_seconds,
            think_output=self.think_output_tokens,
        )


def _observed_mode(measured, kind, *, seconds, output_tokens):
    # An observed span is evidence, not a newly measured model context limit.
    RequestBudget(1, output_tokens, seconds)
    samples = [sample for sample in measured.samples if sample.kind == kind]

    def prefix_limit(fits):
        # A known miss blocks higher observed cutoffs, including equal-length
        # samples in different languages. No seconds-per-char extrapolation.
        first_miss = min((s.input_chars for s in samples if not fits(s)), default=float("inf"))
        return max((s.input_chars for s in samples if s.input_chars < first_miss), default=0)

    # The same model slot supplies the observed token span. Latency and
    # input-character evidence remain local to each output-contract family.
    span = (measured.question_context_tokens if kind in ("QUESTION", "STRUCTURED_QUESTION")
            else measured.stable_context_tokens)
    capacity = prefix_limit(
        lambda sample: sample.input_tokens + output_tokens <= span
    )
    speed = prefix_limit(lambda sample: sample.response_ms <= seconds * 1000)
    if not min(capacity, speed):
        raise ValueError(f"insufficient observed {kind} evidence for the requested bounds")
    return RequestBudget(min(capacity, speed), output_tokens, seconds)


def derive_observed_budgets(
    measured: "Measurements", *, select_seconds: float, think_seconds: float, think_output: int
) -> CognitionBudgets:
    """Use explicit caller targets and only cutoffs supported by recorded probes."""
    select = _observed_mode(measured, "SELECT", seconds=select_seconds, output_tokens=1)
    think = _observed_mode(measured, "THINK", seconds=think_seconds, output_tokens=think_output)
    question = structured = None
    if measured.question_context_tokens is not None:
        # The shared input ceiling must also fit LOW's shorter deadline.
        # Per-request depth still applies its existing output/time limit.
        _, tokens, seconds = QuestionDepth.LOW.limits
        bound = _observed_mode(measured, "QUESTION", seconds=min(think_seconds, seconds),
                               output_tokens=min(think_output, tokens))
        question = RequestBudget(bound.max_input_chars, think_output, think_seconds)
        if any(sample.kind == "STRUCTURED_QUESTION" for sample in measured.samples):
            tokens, seconds = QuestionDepth.LOW.output_limits(structured=True)
            structured = _observed_mode(
                measured, "STRUCTURED_QUESTION", seconds=seconds, output_tokens=tokens,
            )
    return CognitionBudgets(select, think, question, structured)
