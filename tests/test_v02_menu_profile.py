"""Explicit companion opt-in; no install, connection, or implicit write grant."""
from dataclasses import replace

import pytest

from relay_v02.menu import MENU_OPERATIONS, current_menu_targets
from relay_v02.minecraft_dev import configured_world
from relay_v02.perception import Frame, Perception, State
from relay_v02.storage import create

BASE = dict(isolated_dev=True, port=25579, username="MenuTrial", chat="off")


def configuration(operations, menu_view=None):
    section = dict(BASE, operations=operations)
    if menu_view is not None:
        section["menu_view"] = menu_view
    return dict(world="minecraft_dev", minecraft_dev=section,
                llama_cpp={"profile": "known", "budget": {}})


def test_explicit_menu_profile(tmp_path):
    world = configured_world(configuration(sorted(MENU_OPERATIONS), "paper_container_v1"), "llama_cpp")
    assert world.operations == MENU_OPERATIONS
    assert world.menu_view == "paper_container_v1"
    # No actual connection. READY still validates the full adapter config later.
    assert world.native(menu=True).menu
    assert world.native(menu=True).host == "127.0.0.1"
    root = tmp_path / "self"
    identity = create(root, "menu profile", [])
    world.provision(root, identity)
    body = world.body(root)
    assert body.config.menu and body.config.host == "127.0.0.1"
    ordinary = configured_world(configuration(["REST"]), "llama_cpp")
    assert ordinary.menu_view == "off" and not ordinary.native().menu


@pytest.mark.parametrize("operations,view", [
    (sorted(MENU_OPERATIONS), None),
    (["OPEN", "CLOSE"], "paper_container_v1"),
    (["REST"], "paper_container_v1"),
    (["REST"], "off"),
])
def test_partial_or_implicit_menu_profile_rejected(operations, view):
    with pytest.raises(ValueError):
        configured_world(configuration(operations, view), "llama_cpp")


@pytest.mark.parametrize("stock,threat,item,expected", [
    (40, 0, "dirt", True), (35, 0, "dirt", True), (4, 0, "dirt", False), (None, 0, "dirt", False),
    (100, None, "dirt", False), (100, 1, "dirt", False),
    (100, 0, "bread", False), (100, 0, "iron_helmet", False),
])
def test_current_excess_safe_storage_only(stock, threat, item, expected):
    perception = Perception("self", "session")
    target = f"deposit:1:1:1:2:28:3:4:{item}"
    frame = Frame("self", "session", 1, 1, (
        State("MenuOffer", 1, target), State("MenuOwned", 1),
        State("Threat", threat), State("Stationary", 1), State("NearbyReady", 1),
        State("BodyHealth", 20),
    ))
    if stock is not None:
        frame = replace(frame, percepts=(*frame.percepts, State("MenuStock", stock, "dirt")))
    assert perception.receive(frame)
    assert bool(current_menu_targets(perception, "DEPOSIT", material_items={"dirt"})) is expected
    # Counts omitted on a later frame cannot be silently inherited.
    fresh = tuple(row for row in frame.percepts if row.type != "MenuStock")
    assert perception.receive(replace(frame, sequence=2, percepts=fresh))
    assert current_menu_targets(perception, "DEPOSIT", material_items={"dirt"}) == ()
