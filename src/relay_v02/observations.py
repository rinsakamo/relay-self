"""Bounds and names for the current v0.2 observation projection."""

LIMITS = {
    "BodyHealth": 20,
    "BodyHunger": 20,
    "ReturnMargin": 20,
    "Inventory": 64,
    "Stationary": 1,
    "BodyBusy": 1,
    "Threat": 1,
    "AtShelter": 1,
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
}


def valid_value(kind, value):
    return kind in LIMITS and (value is None or type(value) is int and 0 <= value <= LIMITS[kind])
