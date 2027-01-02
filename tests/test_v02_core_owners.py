"""Compatibility aliases do not define a second cognition or action owner."""
from relay_v02 import (
    action,
    agro,
    area_exploration,
    body_facts,
    capability,
    cognition,
    context,
    creation,
    decision,
    dev_trace,
    execution,
    schema,
    survival,
    walk,
)


def test_existing_imports_resolve_to_canonical_objects():
    assert decision.Schema is schema.Schema
    assert decision.Capability is capability.Capability
    assert decision.Context is context.Context
    assert decision.Cognition is cognition.Cognition
    assert execution.Action is action.Action
    assert execution.Result is action.Result
    # Every compatibility export is the identical object from a canonical
    # owner, not a forwarding implementation or a separate saved state.
    assert decision.trace is dev_trace
    owners = (body_facts, schema, capability, context, cognition, agro, area_exploration,
              creation, survival, walk)
    for name, value in vars(decision).items():
        if not name.startswith("__") and name != "trace":
            assert any(getattr(owner, name, object()) is value for owner in owners), name
