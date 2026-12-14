"""Bounds and names for the current v0.2 observation projection."""

LIMITS = {
    "BodyHealth": 20,
    "BodyHunger": 20,
    "ReturnMargin": 20,
    "HandReady": 1,
    "NearbyReady": 1,
    "Resting": 1,
    "HostileEntity": 2**31 - 1,
    "HostileInReach": 1,
    "HostileSeenSince": 2**63 - 1,
    # Runtime-only native block cells, never targets or prompt fields.
    "PositionX": 30_000_000,
    "PositionY": 2_048,
    "PositionZ": 30_000_000,
    "NearbyCount": 16,
    "Inventory": 64,
    "Stationary": 1,
    "BodyBusy": 1,
    "Threat": 1,
    "AtShelter": 1,
    "StepTarget": 2**53 - 1,
    "StepOpen": 1,
    "AtStep": 1,
}

# A required projection key may still have an UNKNOWN value. Optionals have no
# key until Perception has received the first frame for that fact.
REQUIRED = {
    "hunger": ("BodyHunger", "self"),
    "health": ("BodyHealth", "self"),
    "bread": ("Inventory", "bread"),
    "stationary": ("Stationary", "self"),
}
OPTIONAL = {
    "apple": ("Inventory", "apple"),
    "return_margin": ("ReturnMargin", "self"),
    "threat": ("Threat", "self"),
    "hand_ready": ("HandReady", "self"),
    "nearby_ready": ("NearbyReady", "self"),
    "resting": ("Resting", "self"),
    "hostile_id": ("HostileEntity", "self"),
    "hostile_reach": ("HostileInReach", "self"),
    "hostile_since": ("HostileSeenSince", "self"),
    "step_target": ("StepTarget", "self"),
    "step_open": ("StepOpen", "self"),
    "at_step": ("AtStep", "self"),
}


def operation_ready(operation, hand, nearby):
    """Availability only: a binding, authorization and dispatch checks are still required."""
    return (operation not in ("EAT", "ATTACK") or hand is True) and (
        operation not in ("MOVE", "REST", "ATTACK") or nearby is True
    )


def valid_value(kind, value):
    if kind in ("PositionX", "PositionY", "PositionZ") and type(value) is int:
        return abs(value) <= LIMITS[kind]
    return kind in LIMITS and (value is None or type(value) is int and 0 <= value <= LIMITS[kind])
