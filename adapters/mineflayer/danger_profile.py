"""Minecraft avoidance risk; no assertion of aggression or authority to attack."""

import json
from importlib.resources import files

_PROFILE = json.loads(
    files("relay_v02").joinpath("world_profiles", "minecraft_danger.json").read_text(
        encoding="utf-8"
    )
)
_RISK_SPECIES = frozenset(_PROFILE["additional_risk_species"])
_NON_AGGRESSIVE = frozenset(_PROFILE["non_aggressive_species"])
_KNOWN_TYPES = frozenset(_PROFILE["known_types"])


def mob_danger(name: str | None, entity_type: str | None) -> bool | None:
    """Classify the native species/type fact without changing identity or authority."""
    if entity_type == "player":
        return False
    if not name or name == "unknown" or entity_type not in _KNOWN_TYPES:
        return None
    if name in _NON_AGGRESSIVE:
        return False
    return entity_type == "hostile" or name in _RISK_SPECIES
