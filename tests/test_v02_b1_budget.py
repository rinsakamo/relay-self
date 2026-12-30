"""Measured DEV budget derivation and ordinary Runtime application."""

import asyncio

import pytest

from relay_v02.budget import derive_observed_budgets
from relay_v02.chat import Speech
from relay_v02.decision import CHAT_GOAL
from relay_v02.profile import Measurements, Sample
from relay_v02.runtime import start
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b4_chat import ChatBody, TraceChat, seen


def test_mode_limits_stop_at_first_measured_capacity_or_timing_miss():
    measured = Measurements(
        400,
        ("A", "B"),
        (
            Sample("SELECT", 300, 290, 100),
            Sample("SELECT", 500, 370, 220),
            Sample("SELECT", 700, 375, 150),
            Sample("THINK", 250, 100, 200),
            Sample("THINK", 450, 390, 250),
            Sample("THINK", 650, 350, 250),
        ),
    )
    got = derive_observed_budgets(
        measured, select_seconds=0.2, think_seconds=1.0, think_output=20
    )
    assert got.select.max_input_chars == 300
    assert got.select.max_output_tokens == 1
    assert got.think.max_input_chars == 250
    assert got.think.max_output_tokens == 20
    assert got.think.max_inference_time == 1.0
    with pytest.raises(ValueError, match="insufficient observed"):
        derive_observed_budgets(
            measured, select_seconds=0.05, think_seconds=1.0, think_output=20
        )


def test_structured_will_has_distinct_observed_latency_and_fixed_reservation():
    measured = Measurements(3000, ("A", "B"), (
        Sample("SELECT", 3000, 500, 100), Sample("THINK", 2000, 800, 200),
        Sample("QUESTION", 4000, 2000, 1000),
        Sample("STRUCTURED_QUESTION", 1500, 1000, 15000),
        Sample("STRUCTURED_QUESTION", 3000, 1700, 21000),
    ), 3000)
    got = derive_observed_budgets(measured, select_seconds=5, think_seconds=12, think_output=256)
    assert got.think.max_output_tokens == got.question.max_output_tokens == 256
    assert got.question.max_input_chars == 4000
    assert got.structured_question.max_input_chars == 1500
    assert got.structured_question.max_output_tokens == 512
    assert got.structured_question.max_inference_time == 20
    # Ordinary successful samples cannot extrapolate a structured timing
    # cutoff when every actual structured probe was too slow.
    from dataclasses import replace
    slow = replace(measured, samples=measured.samples[:3] + (measured.samples[-1],))
    with pytest.raises(ValueError, match="insufficient observed STRUCTURED_QUESTION"):
        derive_observed_budgets(slow, select_seconds=5, think_seconds=12, think_output=256)


@pytest.mark.parametrize("allow_think", [True, False])
def test_normal_runtime_uses_configured_mode_limits(tmp_path, allow_think):
    root = tmp_path / "self"
    create(root, "fixture", [])
    measured = Measurements(
        500,
        ("A", "B"),
        (
            Sample("SELECT", 3000, 200, 10),
            Sample("THINK", 3000 if allow_think else 4, 50, 10),
        ),
    )

    class Backend(TraceChat):
        reservations = ()

        def begin_reply(self, request, *, max_tokens=None):
            self.reservations += (max_tokens,)
            return super().begin_reply(request, max_tokens=max_tokens)

    async def case():
        stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()
        backend, body = Backend(choose="CHAT"), ChatBody()
        budget = derive_observed_budgets(
            measured, select_seconds=1, think_seconds=1, think_output=30
        )

        def active(session):
            owner = session.execution.cognition
            owner.configure_budgets(budget)
            with pytest.raises(RuntimeError, match="fixed"):
                owner.configure_budgets(budget)
            ready.set_result(session)

        worker = asyncio.create_task(start(root, backend, body, stop, active))
        try:
            session = await asyncio.wait_for(ready, 2)
            await seen(session, body, Speech(1, "どこに作る？", "A", "A"))
            if allow_think:
                await until(lambda: any(
                    e["event_type"] == "RUN_ENDED" for e in session.individual.continuity.history
                ))
            else:
                # A definitely unrepresentable L2 input is now filtered
                # before L1, rather than creating a doomed response Run.
                execution = session.execution
                await until(lambda: not execution.pending.is_set() and not execution.recognition.locked())
                assert CHAT_GOAL in execution.capability.goals
                assert not execution.cognition.context.presentable()
                assert not any(e["event_type"] == "RUN_ENDED" for e in session.individual.continuity.history)
            assert backend.reservations == ((30,) if allow_think else ())
            assert len(body.sent) == int(allow_think)
            assert len(backend.selects) == int(allow_think)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())
