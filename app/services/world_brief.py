"""What the Dungeon Master is told about the world: only what is near and known."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from app.schemas.state import CampaignState
from app.schemas.world import Landmark
from app.services import world_service
from app.services.hexgrid import HEX_MILES, STEPS, Hex, direction_to, distance, neighbours
from app.services.world_atlas import Atlas

MAX_WORLD = 3_000
MAX_PLACES = 8
# Places beyond those that the story has just mentioned.
MAX_RECALLED = 4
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


def _terrain(atlas: Atlas, here: Hex) -> str:
    around = zip(STEPS, neighbours(here), strict=True)
    return ", ".join(f"{name} {atlas.terrain_at(place)}" for name, place in around)


def _place(item: Landmark, where: str = "") -> str:
    note = f". {_short(item.note)}" if item.note else ""
    return f"- {item.name}, {item.kind}{where}{note}"


def _places(
    state: CampaignState, here: Hex, mention: Callable[[str], int]
) -> tuple[list[str], list[str]]:
    """The places nearby, and others just mentioned. The best matches come first."""

    def steps(item: Landmark) -> int:
        return distance(here, (item.q, item.r))

    places = sorted(state.landmarks or [], key=lambda item: (steps(item), item.id))
    near = [item for item in places[:MAX_PLACES] if steps(item) <= PLACE_RADIUS]
    # Sorting keeps the order by distance among equally good matches.
    recalled = sorted(
        (item for item in places[len(near) :] if mention(item.name)),
        key=lambda item: -mention(item.name),
    )
    near.sort(key=lambda item: -mention(item.name))
    return (
        [_place(item, f" ({_where(here, (item.q, item.r))})") for item in near],
        # Without distance or direction, which would tell where the party is.
        [_place(item) for item in recalled[:MAX_RECALLED]],
    )


def _realm(state: CampaignState, atlas: Atlas, here: Hex) -> str:
    cell = atlas.realm_at(here)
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


def describe(
    state: CampaignState, atlas: Atlas | None, mention: Callable[[str], int] = lambda name: 0
) -> str | None:
    """None while the world is off, and only then can atlas be None. mention tells how well a
    name matches the latest story, with 0 for not at all."""
    if state.world_seed is None:
        return None
    if atlas is None:
        # Making one from the seed could describe another map than the player sees.
        raise ValueError("A world that is on needs its atlas")
    here = (state.position.q, state.position.r)
    minutes = state.clock.minutes
    weather = atlas.weather_at(here, minutes // world_service.DAY)
    near, recalled = _places(state, here, mention)
    lines = [
        f"Time: {world_service.describe_time(minutes)}. Weather: {weather}",
        f"The party is in {atlas.terrain_at(here)} at hex ({here[0]}, {here[1]})",
        f"Next to it: {_terrain(atlas, here)}",
        _realm(state, atlas, here),
        # Before those nearby, as the end is cut if this gets too long.
        *(["Other known places, mentioned lately:", *recalled] if recalled else []),
        "Places nearby:",
        *(near or ["- none known"]),
    ]
    rumors = list(_rumors(state, here))
    if rumors:
        lines += ["Rumors people here may have heard:", *rumors]
    # The end holds the rumors, which matter least.
    while len(lines) > 1 and sum(len(line) + 1 for line in lines) > MAX_WORLD:
        lines.pop()
    return "\n".join(lines)
