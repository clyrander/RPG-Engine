"""Whether the parts of a blueprint fit together. No database or network access here.

Errors would leave it unclear what to make, or could not be stored. Everything else that
looks wrong is a warning, as the author may have meant it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from app.schemas.blueprint import Blueprint, Issue, Story
from app.schemas.common import MATURE_RATINGS
from app.services.names import name_key

# Something should not be inside a smaller place.
_SIZES = {"continent": 0, "region": 1, "settlement": 2, "poi": 3, "dungeon": 3}


class _Findings:
    def __init__(self) -> None:
        self.errors: list[Issue] = []
        self.warnings: list[Issue] = []

    def error(self, path: str, message: str, *, spoiler: bool = False) -> None:
        self.errors.append(Issue(path=path, message=message, spoiler=spoiler))

    def warn(self, path: str, message: str, *, spoiler: bool = False) -> None:
        self.warnings.append(Issue(path=path, message=message, spoiler=spoiler))

    def refer(
        self, path: str, name: str | None, known: set[str], group: str, *, spoiler: bool = False
    ) -> None:
        if name and name_key(name) not in known:
            self.warn(path, f'"{name}" is not one of the {group}', spoiler=spoiler)


def _keys(found: _Findings, names: Iterable[tuple[str, str, bool]]) -> set[str]:
    """The keys of (path, name, is hidden). Names are how the parts refer to each other."""
    keys: set[str] = set()
    for path, name, hidden in names:
        key = name_key(name)
        if not key:
            found.error(path, "The name needs at least one visible character", spoiler=hidden)
        elif key in keys:
            found.error(path, f'"{name}" is used more than once', spoiler=hidden)
        keys.add(key)
    return keys


def _in_circles(links: Mapping[str, str]) -> set[str]:
    """The keys that lead back to themselves."""
    circular = set()
    for start in links:
        seen, current = set(), links[start]
        while current in links and current not in seen and current != start:
            seen.add(current)
            current = links[current]
        if current == start:
            circular.add(start)
    return circular


def _check_locations(found: _Findings, blueprint: Blueprint) -> set[str]:
    locations = blueprint.locations
    keys = _keys(
        found,
        ((f"locations.{n}.name", item.name, not item.known) for n, item in enumerate(locations)),
    )
    start = name_key(blueprint.start.location)
    found.refer("start.location", blueprint.start.location, keys, "locations")
    if locations and not start:
        found.warn("start.location", "Choose the location where the story begins")

    types = {name_key(item.name): item.type for item in locations}
    parents = {name_key(item.name): name_key(item.parent) for item in locations if item.parent}
    # An exact place and the start itself are not measured from anything.
    origins = {
        name_key(item.name): name_key(item.map.from_)
        for item in locations
        if item.map and item.map.from_ and not item.map.at and name_key(item.name) != start
    }
    has_map = blueprint.start.world and any(item.map for item in locations)
    nested, measured = _in_circles(parents), _in_circles(origins)
    for number, item in enumerate(locations):
        path, key, hidden = f"locations.{number}", name_key(item.name), not item.known
        found.refer(f"{path}.parent", item.parent, keys, "locations", spoiler=hidden)
        if key in nested:
            message = f'"{item.name}" is inside itself, through its parents'
            found.error(f"{path}.parent", message, spoiler=hidden)
        elif _SIZES[types.get(name_key(item.parent), "continent")] > _SIZES[item.type]:
            message = f'A {item.type} is inside the smaller "{item.parent}"'
            found.warn(f"{path}.parent", message, spoiler=hidden)
        if item.encounters and not has_map:
            message = "Encounters happen after travel, so they need places on the world map"
            found.warn(f"{path}.encounters", message, spoiler=True)
        if (pin := item.map) is None:
            continue
        found.refer(f"{path}.map.from", pin.from_, keys, "locations", spoiler=hidden)
        if key in measured:
            message = f'The position of "{item.name}" is measured from itself'
            found.error(f"{path}.map.from", message, spoiler=hidden)
        if key == start and (pin.at or pin.from_ or pin.direction or pin.distance):
            message = "The story begins here, so the rest of the map is measured from it"
            found.warn(f"{path}.map", message, spoiler=hidden)
        elif not pin.at and (pin.direction is None) != (not pin.distance):
            message = "A place on the map needs both a direction and a distance"
            found.warn(f"{path}.map", message, spoiler=hidden)
        if pin.radius and item.type != "region":
            found.warn(f"{path}.map.radius", "Only a region has a radius", spoiler=hidden)
    return keys


def _check_people(found: _Findings, blueprint: Blueprint, places: set[str]) -> None:
    factions = _keys(
        found,
        ((f"factions.{n}.name", item.name, False) for n, item in enumerate(blueprint.factions)),
    )
    people = _keys(
        found,
        ((f"npcs.{n}.name", item.name, not item.known) for n, item in enumerate(blueprint.npcs)),
    )
    for number, faction in enumerate(blueprint.factions):
        path = f"factions.{number}"
        found.refer(f"{path}.headquarters", faction.headquarters, places, "locations", spoiler=True)
        for index, leader in enumerate(faction.leaders):
            found.refer(f"{path}.leaders.{index}", leader, people, "NPCs", spoiler=True)

    pairs = set()
    for number, relation in enumerate(blueprint.faction_relations):
        path = f"faction_relations.{number}.between"
        pair = frozenset(map(name_key, relation.between))
        if len(pair) == 1:
            found.error(path, "A faction cannot have a relation with itself")
        elif pair in pairs:
            found.error(path, f"{' and '.join(relation.between)} already have a relation")
        pairs.add(pair)
        for index, name in enumerate(relation.between):
            found.refer(f"{path}.{index}", name, factions, "factions")

    is_mature = blueprint.content_rating in MATURE_RATINGS
    for number, npc in enumerate(blueprint.npcs):
        path, hidden = f"npcs.{number}", not npc.known
        found.refer(f"{path}.location", npc.location, places, "locations", spoiler=hidden)
        for index, name in enumerate(npc.factions):
            found.refer(f"{path}.factions.{index}", name, factions, "factions", spoiler=hidden)
        if is_mature and not npc.age:
            message = f'"{npc.name}" has no age, so the content limits rule out sexual content'
            found.warn(f"{path}.age", message, spoiler=hidden)


def _check_story(found: _Findings, story: Story, places: set[str]) -> None:
    """The notebook cannot hold a plot without these texts."""
    if story.main is not None:
        for field in ("truth", "hook"):
            if not getattr(story.main, field):
                found.error(f"story.main.{field}", f"The main plot needs a {field}", spoiler=True)
        if not any(act.reveals for act in story.acts):
            message = "Without discoveries in the acts, the main plot can end too early"
            found.warn("story.acts", message, spoiler=True)
    elif story.acts:
        message = "Without a main plot, the Dungeon Master plans one that ignores the acts"
        found.warn("story.main", message, spoiler=True)
    for number, act in enumerate(story.acts):
        path = f"story.acts.{number}"
        if not act.milestones and not act.reveals:
            message = f'"{act.title}" has no milestones or discoveries, so it ends at once'
            found.warn(path, message, spoiler=True)
        if bool(act.escalation.trigger) != bool(act.escalation.effect):
            message = "An escalation needs both a trigger and an effect"
            found.warn(f"{path}.escalation", message, spoiler=True)

    _keys(found, ((f"story.clocks.{n}.title", c.title, True) for n, c in enumerate(story.clocks)))
    for number, clock in enumerate(story.clocks):
        path = f"story.clocks.{number}"
        if not clock.goal:
            found.error(f"{path}.goal", f'"{clock.title}" needs a goal', spoiler=True)
        if not clock.steps:
            found.error(f"{path}.steps", f'"{clock.title}" needs at least one step', spoiler=True)

    quests = story.side_quests
    _keys(
        found,
        ((f"story.side_quests.{n}.title", q.title, not q.known) for n, q in enumerate(quests)),
    )
    for number, quest in enumerate(quests):
        path, hidden = f"story.side_quests.{number}", not quest.known
        found.refer(f"{path}.location", quest.location, places, "locations", spoiler=hidden)
        for field in ("hook", "truth"):
            if hidden and not getattr(quest, field):
                message = f'The hidden quest "{quest.title}" needs a {field}'
                found.error(f"{path}.{field}", message, spoiler=True)


def review(blueprint: Blueprint) -> tuple[list[Issue], list[Issue]]:
    """The errors and the warnings, in the order of the file's sections."""
    found = _Findings()
    places = _check_locations(found, blueprint)
    _check_people(found, blueprint, places)
    _check_story(found, blueprint.story, places)
    limit = blueprint.players.classes
    if limit.mode == "allow" and not limit.names:
        found.error("players.classes.names", "Choose at least one class that is allowed")
    return found.errors, found.warnings
