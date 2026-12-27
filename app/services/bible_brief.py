"""What the prompts are told of the campaign bible. No database or network access here.

What is secret, or about something the player does not know of, is kept apart from the rest,
as it needs the rules for secrets with it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from app.schemas.blueprint import Blueprint, CastMember, Faction, Location
from app.services.names import name_key

# In characters. The bible itself is never cut.
MAX_LORE = 1_500
MAX_SCENE = 8_000
MAX_OUTLINE = 12_000
MAX_SHORT = 300
# The best matches in a scene.
MAX_PLACES = 4
MAX_PEOPLE = 6
MAX_NEARBY = 8
MAX_FACTIONS = 4
MAX_RELATIONS = 8
MAX_ERAS = 2


@dataclass(frozen=True)
class Scene:
    public: list[str]
    secret: list[str]


def _flat(text: str, limit: int | None = None) -> str:
    text = " ".join(text.split())
    if limit is None or len(text) <= limit:
        return text
    return f"{text[: limit - 1].rstrip()}…"


def _entry(title: str, limit: int | None = None, **parts: str) -> str:
    """One thing and what is known of it, with a line for each part that is not empty."""
    lines = [
        f"  {name.replace('_', ' ').capitalize()}: {_flat(text, limit)}"
        for name, text in parts.items()
        if text
    ]
    return "\n".join([f"- {title}", *lines])


def _fitting(entries: Iterable[str], limit: int) -> list[str]:
    """The first entries that fit, and always at least one."""
    kept: list[str] = []
    for entry in entries:
        limit -= len(entry) + 1
        if kept and limit < 0:
            break
        kept.append(entry)
    return kept


# --- For every turn ----------------------------------------------------------


def core(bible: Blueprint) -> list[str]:
    """Tone, house rules and how the world works, with what matters most first."""
    setting = bible.setting
    parts = {
        "Tone": _flat(bible.tone.description),
        "House rules": bible.players.house_rules,
        "Setting": _flat(setting.summary),
        "Magic": _flat(setting.magic, MAX_LORE),
        "Technology": _flat(setting.technology, MAX_LORE),
        "Cosmology": _flat(setting.cosmology, MAX_LORE),
        "Calendar": _flat(setting.calendar, MAX_LORE),
    }
    return [f"{name}: {text}" for name, text in parts.items() if text]


def boundaries(bible: Blueprint | None, *, picture: bool = False) -> list[str]:
    """What the players do not want to meet. Never left out for lack of room."""
    if bible is None:
        return []
    lines, veils = bible.tone.lines, bible.tone.veils
    groups = [
        ("Lines. These never appear, are never mentioned and never happen", lines),
        ("Veils. These may happen, but only out of sight and without any details", veils),
    ]
    if picture:
        groups = [("Never show any of this, even if the scene has it", [*lines, *veils])]
    texts = [
        "\n".join([f"{title}:", *(f"- {_flat(entry)}" for entry in entries)])
        for title, entries in groups
        if entries
    ]
    if not texts:
        return []
    return ["\n".join(["These boundaries come before the content rating and the guide.", *texts])]


def opening(bible: Blueprint) -> str:
    """How the first scene starts."""
    place = bible.start.location
    where = f"The story begins in {place}." if place else ""
    return "\n".join(filter(None, [bible.players.starting_hook, where]))


# --- For one scene -----------------------------------------------------------


def _best[T](items: Iterable[T], score: Callable[[T], int], limit: int) -> list[T]:
    found = [(score(item), item) for item in items]
    # Sorting keeps the author's order among equally good matches.
    found = sorted((pair for pair in found if pair[0]), key=lambda pair: -pair[0])
    return [item for _, item in found[:limit]]


def _with_parents(places: list[Location], by_key: dict[str, Location]) -> list[Location]:
    """The places, and then what they are inside."""
    found = {name_key(place.name): place for place in places}
    for place in places:
        while (key := name_key(place.parent)) in by_key and key not in found:
            place = found[key] = by_key[key]
    return list(found.values())


def _place_title(place: Location) -> str:
    return f"{place.name}, {place.type}{f' in {place.parent}' if place.parent else ''}"


def _person_title(npc: CastMember) -> str:
    return ", ".join(filter(None, [npc.name, npc.role, npc.age and f"age {npc.age}"]))


def _faction_secrets(item: Faction, limit: int | None = None) -> str:
    return _entry(
        item.name,
        limit,
        goal=item.goal,
        hidden_agenda=item.hidden_agenda,
        leaders=", ".join(item.leaders),
        resources=item.resources,
        influence=f"{item.influence} of 5",
        headquarters=item.headquarters,
    )


def _add_people(
    found: Scene, people: list[CastMember], met: set[str], known_places: set[str]
) -> None:
    for npc in people:
        parts = {
            "known_for": npc.public,
            "appearance": npc.appearance,
            "voice": npc.voice,
            "factions": ", ".join(npc.factions),
        }
        secrets = npc.secrets.model_dump()
        # Where someone is must not give away a place that is hidden.
        where = {"location": npc.location}
        (parts if name_key(npc.location) in known_places else secrets).update(where)
        if name_key(npc.name) in met:
            found.public.append(_entry(_person_title(npc), **parts))
            if any(secrets.values()):
                found.secret.append(_entry(npc.name, **secrets))
        else:
            title = f"{_person_title(npc)}. The player has not met them"
            attitude = {"first_attitude_to_the_party": npc.disposition}
            found.secret.append(_entry(title, **parts, **secrets, **attitude))


def _add_places(found: Scene, places: list[Location], known: set[str]) -> None:
    for place in places:
        parts = {
            "description": place.description,
            "mood": place.mood,
            "dangers": place.dangers,
            "economy": place.economy,
        }
        if name_key(place.name) in known:
            found.public.append(_entry(_place_title(place), **parts))
            if place.secret:
                found.secret.append(_entry(place.name, secret=place.secret))
        else:
            title = f"{_place_title(place)}. Hidden until the story reveals it"
            found.secret.append(_entry(title, **parts, secret=place.secret))


def _add_rumors(found: Scene, places: list[Location], known: set[str]) -> None:
    """What people say at the places, apart from hidden ones, and what is behind it."""
    for place in places:
        if name_key(place.name) not in known:
            continue
        for rumor in place.rumors:
            text = _flat(rumor.text)
            found.public.append(f"- Rumor at {place.name}: {text}")
            if rumor.truth:
                found.secret.append(f'- Behind the rumor "{text}": {_flat(rumor.truth)}')


def _add_nearby(
    found: Scene, people: list[CastMember], met: set[str], known_places: set[str]
) -> None:
    """Only who and where they are, as nobody has mentioned them."""
    public, secret = [], []
    for npc in people:
        is_public = name_key(npc.name) in met and name_key(npc.location) in known_places
        (public if is_public else secret).append(f"{_person_title(npc)}, at {npc.location}")
    if public:
        found.public.append(f"- Others at these places: {'; '.join(public[:MAX_NEARBY])}")
    if secret:
        title = "Others at these places, unknown to the player"
        found.secret.append(f"- {title}: {'; '.join(secret[:MAX_NEARBY])}")


def _add_factions(found: Scene, bible: Blueprint, factions: list[Faction]) -> None:
    for item in factions:
        found.public.append(_entry(f"{item.name}, faction", public_front=item.public_front))
        found.secret.append(_faction_secrets(item))
    keys = {name_key(item.name) for item in factions}
    relations = [r for r in bible.faction_relations if keys & set(map(name_key, r.between))]
    for item in relations[:MAX_RELATIONS]:
        pair = " and ".join(item.between)
        found.public.append(_entry(f"{pair}: {item.stance}", note=item.note))
        if item.secret:
            found.secret.append(_entry(pair, secret=item.secret))


def _known(bible: Blueprint, met: set[str], places: set[str]) -> tuple[set[str], set[str]]:
    """The keys of the people and places the player knows, from the start or by now."""
    return (
        met | {name_key(npc.name) for npc in bible.npcs if npc.known},
        places | {name_key(item.name) for item in bible.locations if item.known},
    )


def scene(
    bible: Blueprint,
    mention: Callable[[str], int],
    *,
    met: set[str],
    places: set[str],
    current: str,
) -> Scene:
    """What matters in a scene, judged by what the player has just read or written.

    mention tells how well a name matches that, with 0 for not at all. met and places are the
    keys of the people and places the player has on record. current is the location the story
    named last, or an empty text.
    """
    met, known = _known(bible, met, places)

    def place_score(item: Location) -> int:
        # Above every mention, as the party is probably there.
        return 3 if name_key(item.name) == name_key(current) else mention(item.name)

    here = _best(bible.locations, place_score, MAX_PLACES)
    here_keys = {name_key(item.name) for item in here}
    people = _best(bible.npcs, lambda npc: mention(npc.name), MAX_PEOPLE)
    others = [
        npc for npc in bible.npcs if npc not in people and name_key(npc.location) in here_keys
    ]
    ties = {name_key(name) for npc in people for name in npc.factions}

    def faction_score(item: Faction) -> int:
        is_tied = name_key(item.name) in ties or name_key(item.headquarters) in here_keys
        return max(mention(item.name), int(is_tied))

    found = Scene([], [])
    _add_people(found, people, met, known)
    by_key = {name_key(item.name): item for item in bible.locations}
    places = _with_parents(here, by_key)
    _add_places(found, places, known)
    _add_nearby(found, others, met, known)
    _add_factions(found, bible, _best(bible.factions, faction_score, MAX_FACTIONS))
    eras = _best(bible.setting.history, lambda item: mention(item.era), MAX_ERAS)
    found.public.extend(_entry(item.era, history=item.text) for item in eras)
    # Last, as the end is cut if this gets too long.
    _add_rumors(found, places, known)
    return Scene(_fitting(found.public, MAX_SCENE), _fitting(found.secret, MAX_SCENE))


# --- For pictures ------------------------------------------------------------


@dataclass(frozen=True)
class Looks:
    """Names, each with what can be seen."""

    people: list[tuple[str, str]]
    places: list[tuple[str, str]]


def looks(bible: Blueprint, *, met: set[str], places: set[str]) -> Looks:
    """What everyone and everything the player knows looks like, and nothing else of them.

    met and places are as in scene(). A picture is shown to the player, so whatever is hidden
    is left out, even if the story has named it.
    """
    met, known = _known(bible, met, places)
    return Looks(
        [
            # The age matters for what a picture may show.
            (npc.name, f"{f'age {npc.age}, ' if npc.age else ''}{_flat(npc.visual_tags)}")
            for npc in bible.npcs
            if npc.visual_tags and name_key(npc.name) in met
        ],
        [
            (item.name, _flat(item.visual_tags))
            for item in bible.locations
            if item.visual_tags and name_key(item.name) in known
        ],
    )


# --- For planning ------------------------------------------------------------


def outline(bible: Blueprint) -> list[str]:
    """The whole bible in short, secrets included, for a plot that has to fit it."""
    entries = [
        _entry(f"Side plot: {q.title}", MAX_SHORT, hook=q.hook, truth=q.truth)
        for q in bible.story.side_quests
    ]
    entries += [_entry(f"Threat: {c.title}", MAX_SHORT, goal=c.goal) for c in bible.story.clocks]
    entries += [_faction_secrets(item, MAX_SHORT) for item in bible.factions]
    entries += [
        _entry(f"{' and '.join(r.between)}: {r.stance}", MAX_SHORT, note=r.note, secret=r.secret)
        for r in bible.faction_relations
    ]
    entries += [
        _entry(
            _person_title(npc),
            MAX_SHORT,
            known_for=npc.public,
            **npc.secrets.model_dump(),
            location=npc.location,
        )
        for npc in bible.npcs
    ]
    entries += [
        _entry(_place_title(p), MAX_SHORT, description=p.description, secret=p.secret)
        for p in bible.locations
    ]
    entries += [_entry(item.era, MAX_SHORT, history=item.text) for item in bible.setting.history]
    return _fitting(entries, MAX_OUTLINE)
