"""Places what a blueprint has on the map, and fits the land to it. No database access here.

Places are put where the author wants them and never moved. Where the seed's land does not fit,
the land is changed instead. The result is stored, so changing this only affects new worlds.
"""

from __future__ import annotations

import time
from collections.abc import Iterable

from app.schemas.blueprint import Blueprint, Issue, Location
from app.schemas.world import Position
from app.schemas.world_layout import Layout, LayoutHex, LayoutPlace, LayoutRegion
from app.services import world_generator as generator
from app.services.hexgrid import Hex, distance, in_range, neighbours, walk
from app.services.names import name_key
from app.services.world_atlas import AnchoredAtlas, Atlas
from app.services.world_generator import PlaceKind, Terrain

# For a region whose author gave no size.
DEFAULT_RADIUS = 3
# For a place whose author gave no kind.
KINDS: dict[str, PlaceKind] = {"settlement": "village", "poi": "other", "dungeon": "ruin"}
# These have an area instead of a place on the map.
AREAS = frozenset({"continent", "region"})
# Rare terrain takes long to look for, and the player is waiting.
SEARCH_SECONDS = 3.0
# Hexes compared for all regions together, and for each of them, when seeds are judged.
MAX_SAMPLES = 400
REGION_SAMPLES = 19
# What decides the land at a place. The lowest counts most.
_OWN, _KIND, _START, _REGION, _SEED = range(5)
# Keeps this choice independent of the generator's.
_SHORE = 201


def is_anchored(blueprint: Blueprint) -> bool:
    return any(item.map is not None for item in blueprint.locations)


# --- Where things are --------------------------------------------------------


def _position(item: Location, start: Hex, found: dict[str, Hex]) -> Hex | None:
    """None if it cannot be told, or not until the place it is measured from is found."""
    pin = item.map
    if pin.at is not None:
        return start[0] + pin.at.q, start[1] + pin.at.r
    origin = found.get(name_key(pin.from_)) if pin.from_ else start
    if origin is None:
        return None
    if pin.direction and pin.distance:
        return walk(origin, pin.direction, pin.distance)[-1]
    # Measured from something without a direction or distance means the same hex.
    is_same = not pin.direction and (pin.distance == 0 or (pin.from_ and pin.distance is None))
    return origin if is_same or item.type in AREAS else None


def _positions(blueprint: Blueprint, here: Location | None, start: Hex) -> dict[str, Hex]:
    """The hexes of all that can be placed, by the keys of their names."""
    found = {name_key(here.name): start} if here else {}
    waiting = {name_key(item.name): item for item in blueprint.locations if item.map}
    while waiting := {key: item for key, item in waiting.items() if key not in found}:
        count = len(found)
        for key, item in waiting.items():
            place = _position(item, start, found)
            if place is not None:
                found[key] = place
        if len(found) > count:
            continue
        # A region measured from nothing is around the start. Other places stay off the map.
        areas = [key for key, item in waiting.items() if item.type in AREAS]
        # First those that do not wait for another, which may then find their own place.
        first = [key for key in areas if name_key(waiting[key].map.from_ or "") not in waiting]
        if not areas:
            break
        found |= dict.fromkeys(first or areas, start)
    return found


def _regions(blueprint: Blueprint, found: dict[str, Hex]) -> list[LayoutRegion]:
    regions = []
    for item in blueprint.locations:
        if item.type == "region" and item.map:
            q, r = found[name_key(item.name)]
            radius = item.map.radius or DEFAULT_RADIUS
            regions.append(
                LayoutRegion(
                    name=item.name,
                    q=q,
                    r=r,
                    radius=radius,
                    terrain=item.map.terrain,
                    # A hidden one only shapes the land.
                    realm=item.known,
                )
            )
    return regions


# --- The land they need ------------------------------------------------------


def _own_terrain(item: Location | None) -> tuple[int, Terrain] | None:
    """What a place asks for itself, and how much that counts."""
    if item is None or item.map is None:
        return None
    # The story can begin in a region of water, but the party still needs land.
    if item.map.terrain and not (item.type in AREAS and item.map.terrain == "water"):
        return _OWN, item.map.terrain
    return (_KIND, "coast") if item.map.kind == "harbor" else None


def _region_terrain(item: Location | None, by_key: dict[str, Location]) -> Terrain | None:
    """That of the nearest region it is inside, even if it lies beyond the region's radius."""
    seen: set[str] = set()
    while item is not None and (key := name_key(item.parent)) not in seen:
        seen.add(key)
        item = by_key.get(key)
        if item is not None and item.type == "region" and item.map and item.map.terrain:
            return item.map.terrain
    return None


def _dry(terrain: Terrain) -> Terrain:
    """Whatever is somewhere needs land to stand on."""
    return "coast" if terrain == "water" else terrain


def _add_water(seed: int, painted: dict[Hex, Terrain], shores: list[Hex], land: Atlas) -> None:
    """Give each coast without water one hex of it, but never where there is a place."""
    places = frozenset(painted)

    def is_water(place: Hex) -> bool:
        return (painted.get(place) or land.terrain_at(place)) == "water"

    def score(place: Hex) -> tuple[int, int]:
        # Beside other water if possible, so that it looks like a bay.
        wet = sum(map(is_water, neighbours(place)))
        return -wet, generator.number(seed, _SHORE, *place)

    for shore in shores:
        around = neighbours(shore)
        free = [place for place in around if place not in places]
        if free and not any(map(is_water, around)):
            painted[min(free, key=score)] = "water"


def _smooth(painted: dict[Hex, Terrain], places: list[Hex], land: AnchoredAtlas) -> None:
    """Make the seed's land right beside the places agree with them about where the sea is.
    Land that the author chose stays as it is."""

    def is_water(place: Hex) -> bool:
        return (painted.get(place) or land.terrain_at(place)) == "water"

    changes: dict[Hex, Terrain] = {}
    for place in places:
        for near in neighbours(place):
            terrain = land.terrain_at(near)
            if near in painted or terrain == "water" or land.region_at(near):
                continue
            is_shore = any(map(is_water, neighbours(near)))
            if is_shore and terrain != "coast":
                changes[near] = "coast"
            elif not is_shore and terrain == "coast":
                inland = "grassland" if painted[place] == "coast" else painted[place]
                changes.setdefault(near, inland)
    painted |= changes


def plan(blueprint: Blueprint, seed: int) -> Layout:
    """The whole layout in the world of a seed. The same arguments give the same answer."""
    by_key = {name_key(item.name): item for item in blueprint.locations}
    here = by_key.get(name_key(blueprint.start.location))
    own, region = _own_terrain(here), _region_terrain(here, by_key)
    wanted = own[1] if own else blueprint.start.terrain or (region and _dry(region))
    atlas = Atlas(seed)
    # Without the wanted terrain, somewhere the party can leave is made to fit.
    start = atlas.find_start(wanted) or atlas.find_start(None) or (0, 0)

    found = _positions(blueprint, here, start)
    # The start first, also if the story does not say what is there.
    spots: list[tuple[Hex, Location | None]] = [(start, here)]
    for item in blueprint.locations:
        if item is not here and item.type not in AREAS and name_key(item.name) in found:
            spots.append((found[name_key(item.name)], item))
    layout = Layout(
        start=Position(q=start[0], r=start[1]),
        places=[
            LayoutPlace(
                name=item.name,
                kind=(item.map and item.map.kind) or KINDS[item.type],
                q=place[0],
                r=place[1],
                # The party can see where it is.
                known=item.known or item is here,
            )
            for place, item in spots
            if item is not None and item.type not in AREAS
        ],
        regions=_regions(blueprint, found),
        terrain=[],
    )
    # The land with only the regions on it.
    land = AnchoredAtlas(seed, layout)

    def choose(place: Hex, item: Location | None, is_start: bool) -> tuple[int, Terrain]:
        if chosen := _own_terrain(item):
            return chosen
        if is_start and blueprint.start.terrain:
            return _START, blueprint.start.terrain
        if inside := _region_terrain(item, by_key):
            return _REGION, _dry(inside)
        return _SEED, _dry(land.terrain_at(place))

    choices: dict[Hex, tuple[int, Terrain]] = {}
    for index, (place, item) in enumerate(spots):
        choice = choose(place, item, index == 0)
        # In a shared hex, the strongest wish wins, and then the first.
        if place not in choices or choice[0] < choices[place][0]:
            choices[place] = choice
    painted = {place: terrain for place, (_, terrain) in choices.items()}
    # Not where only a region is a coast, or it would be full of ponds.
    shores = [p for p, (rank, terrain) in choices.items() if terrain == "coast" and rank <= _START]
    _add_water(seed, painted, shores, land)
    _smooth(painted, list(choices), land)
    terrain = [LayoutHex(q=q, r=r, terrain=name) for (q, r), name in sorted(painted.items())]
    return layout.model_copy(update={"terrain": terrain})


# --- What the author may not expect ------------------------------------------


def _shares_on_purpose(item: Location) -> bool:
    """Whether the author put it where something else is."""
    pin = item.map
    if pin is None or pin.at is not None or pin.direction:
        return False
    return pin.distance == 0 or bool(pin.from_ and pin.distance is None)


def _region_of(
    item: Location, by_key: dict[str, Location], regions: dict[str, LayoutRegion]
) -> LayoutRegion | None:
    """The nearest region on the map that a place is inside, by its parents."""
    seen: set[str] = set()
    while (key := name_key(item.parent)) in by_key and key not in seen:
        if key in regions:
            return regions[key]
        seen.add(key)
        item = by_key[key]
    return None


def review(blueprint: Blueprint, layout: Layout) -> list[Issue]:
    """Warnings about where things ended up. What blueprint_check finds is not repeated, apart
    from places left off the map."""
    by_key = {name_key(item.name): item for item in blueprint.locations}
    spots = {name_key(item.name): (item.q, item.r) for item in layout.places}
    regions = {name_key(item.name): item for item in layout.regions}
    painted = {(item.q, item.r): item.terrain for item in layout.terrain}
    start = layout.start.q, layout.start.r
    # Where something hidden can be the reason for the land.
    secret = {spots[key] for key, item in by_key.items() if key in spots and not item.known}
    # The start comes first, as it was there before the others.
    here = name_key(blueprint.start.location)
    first = {spots[here]: by_key[here]} if here in spots else {}
    found: list[Issue] = []

    def warn(path: str, message: str, *, spoiler: bool) -> None:
        found.append(Issue(path=path, message=message, spoiler=spoiler))

    for number, item in enumerate(blueprint.locations):
        key, path, hidden = name_key(item.name), f"locations.{number}.map", not item.known
        if item.type in AREAS:
            continue
        if key not in spots:
            if item.map is not None:
                message = f'"{item.name}" has no position, so it is left off the map'
                warn(path, message, spoiler=hidden)
            continue
        place = spots[key]
        if not _shares_on_purpose(item):
            other = first.setdefault(place, item)
            if other is not item:
                message = f'"{item.name}" is in the same hex as "{other.name}"'
                warn(path, message, spoiler=hidden or not other.known)
        own = _own_terrain(item)
        if own is not None and painted[place] != own[1]:
            message = f'"{item.name}" needs {own[1]}, but its hex became {painted[place]}'
            warn(path, message, spoiler=place in secret)
        region = _region_of(item, by_key, regions)
        if region is not None:
            steps = distance(place, (region.q, region.r))
            if steps > region.radius:
                message = (
                    f'"{item.name}" is {steps} hexes from the middle of "{region.name}", '
                    f"beyond its radius of {region.radius}"
                )
                is_known = by_key[name_key(region.name)].known
                warn(path, message, spoiler=hidden or not is_known)

    wanted = blueprint.start.terrain
    if wanted and painted[start] != wanted:
        message = f"The story begins in {painted[start]} instead, as what is there needs it"
        warn("start.terrain", message, spoiler=start in secret)
    return found


# --- Choosing a seed ---------------------------------------------------------


def conflicts(seed: int, layout: Layout) -> float:
    """How much of the seed's land had to be changed: one for each place, and up to one for
    each region."""
    atlas = Atlas(seed)
    painted = {(item.q, item.r): item.terrain for item in layout.terrain}
    spots = {(item.q, item.r) for item in (layout.start, *layout.places)}
    total = float(sum(atlas.terrain_at(place) != painted[place] for place in spots))
    regions = [item for item in layout.regions if item.terrain]
    limit = max(1, min(REGION_SAMPLES, MAX_SAMPLES // max(1, len(regions))))
    for region in regions:
        # As in AnchoredAtlas, where a coast keeps its sea.
        fitting = {region.terrain, "water"} if region.terrain == "coast" else {region.terrain}
        area = list(in_range((region.q, region.r), region.radius))
        # Spread out evenly, as looking at every hex would take too long.
        sample = area[:: -(-len(area) // limit)]
        total += sum(atlas.terrain_at(p) not in fitting for p in sample) / len(sample)
    return total


def find(blueprint: Blueprint, seeds: Iterable[int]) -> tuple[int, Layout]:
    """The seed whose land fits best, with its layout. The first one is always tried."""
    deadline = time.monotonic() + SEARCH_SECONDS
    best: tuple[float, int, Layout] | None = None
    for seed in seeds:
        layout = plan(blueprint, seed)
        score = conflicts(seed, layout)
        if best is None or score < best[0]:
            best = score, seed, layout
        if best[0] == 0 or time.monotonic() > deadline:
            break
    if best is None:
        raise ValueError("There are no seeds to choose from")
    return best[1], best[2]
