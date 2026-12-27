"""World-specific initial knowledge, not observed game effects or authority."""

import json
from importlib.resources import files

MINECRAFT_FOOD_PROFILE = "minecraft-food-v3"

def minecraft_food_profile():
    data = json.loads(
        files("relay_v02").joinpath("world_profiles", "minecraft_food.json").read_text(
            encoding="utf-8"
        )
    )
    return {key: tuple(tuple(row) if isinstance(row, list) else row for row in value)
            for key, value in data.items()}


def minecraft_classifications():
    profile = minecraft_food_profile()
    return {
        **dict.fromkeys(profile["food"], "Food"),
        **dict.fromkeys((f"entity:{name}" if name in profile["edible"] else name
                         for name in profile["food_source"]), "FoodSource"),
    }


def minecraft_building_profile():
    """Pinned Body geometry vocabulary, not Self motives or an execution permit."""
    return json.loads(files("relay_v02").joinpath("world_profiles", "minecraft_building.json").read_text(encoding="utf-8"))


def minecraft_materials_profile():
    """The bounded resource/recipe vocabulary of the current Body, not a craft permission."""
    return json.loads(files("relay_v02").joinpath("world_profiles", "minecraft_materials.json").read_text(encoding="utf-8"))
