"""What the Dungeon Master is told about the world: only what is near and known."""

from __future__ import annotations

from collections.abc import Iterable

from app.schemas.state import CampaignState
from app.services import world_generator as generator
from app.services import world_service
from app.services.hexgrid import HEX_MILES, STEPS, Hex, direction_to, distance, neighbours

MAX_WORLD = 3_000
MAX_PLACES = 8
MAX_RUMORS = 5
PLACE_RADIUS = 12
RUMOR_RADIUS = 25
MAX_NOTE = 160


def _where(here: Hex, place: Hex) -> str:
    steps = distance(here, place)
    if steps == 0:
        return "here"
    hexes = "1 hex" if steps == 1 else f"{steps} hexes"
    return f"{hexes} {direction_to(here, place)}, {steps * HEX_MILES} miles"


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_NOTE else f"{text[: MAX_NOTE - 1].rstrip()}…"


def _terrain(seed: int, here: Hex) -> str:
    around = zip(STEPS, neighbours(here), strict=True)
    return ", ".join(f"{name} {generator.terrain_at(seed, place)}" for name, place in around)


def _places(state: CampaignState, here: Hex) -> Iterable[str]:
    near = sorted(
        (distance(here, (item.q, item.r)), item.id, item) for item in state.landmarks or []
    )
    for steps, _, item in near[:MAX_PLACES]:
        if steps <= PLACE_RADIUS:
            note = f". {_short(item.note)}" if item.note else ""
            yield f"- {item.name}, {item.kind} ({_where(here, (item.q, item.r))}){note}"


def _realm(state: CampaignState, here: Hex) -> str:
    cell = generator.realm_at(state.world_seed, here)
    realms = world_service.realms_out(state.realms)
    ids = {(item.cell_x, item.cell_y): item.id for item in state.realms.realms}
    realm = next((item for item in realms if item.id == ids.get(cell)), None)
    if realm is None:
        return "Realm: none, this is nobody's land"
    lines = [f"Realm: {realm.name}, a {realm.kind}. {_short(realm.note)}".rstrip()]
    if realm.relations:
        others = ", ".join(f"{item.name} ({item.attitude})" for item in realm.relations)
        lines.append(f"Its neighbours: {others}")
    return "\n".join(lines)


def _rumors(state: CampaignState, here: Hex) -> Iterable[str]:
    current = [
        item
        for item in state.rumors or []
        if item.expires > state.clock.minutes
        and distance(here, (item.q, item.r)) <= RUMOR_RADIUS
    ]
    for item in current[-MAX_RUMORS:][::-1]:
        yield f"- {_short(item.text)} ({_where(here, (item.q, item.r))})"


def describe(state: CampaignState) -> str | None:
    """None while the world is off."""
    if state.world_seed is None:
        return None
    seed, here = state.world_seed, (state.position.q, state.position.r)
    minutes = state.clock.minutes
    weather = generator.weather_at(seed, here, minutes // world_service.DAY)
    lines = [
        f"Time: {world_service.describe_time(minutes)}. Weather: {weather}",
        f"The party is in {generator.terrain_at(seed, here)} at hex ({here[0]}, {here[1]})",
        f"Next to it: {_terrain(seed, here)}",
        _realm(state, here),
        "Places nearby:",
        *(list(_places(state, here)) or ["- none known"]),
    ]
    rumors = list(_rumors(state, here))
    if rumors:
        lines += ["Rumors people here may have heard:", *rumors]
    # The end holds the rumors, which matter least.
    while len(lines) > 1 and sum(len(line) + 1 for line in lines) > MAX_WORLD:
        lines.pop()
    return "\n".join(lines)
