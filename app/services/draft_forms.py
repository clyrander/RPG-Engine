"""The parts of a blueprint that the LLM can draft.

FORMS is both what the LLM is shown and what is read from its reply, so whatever is not in it
is never drafted: boundaries, limits, rules and the style of pictures are the player's own
choices. Exact places on the map are meant for imported maps.
"""

from __future__ import annotations

from typing import Any

from app.schemas.blueprint import DraftRequest

FORMS: dict[str, Any] = {
    "metadata": {
        "title": "Name of the campaign, a few words",
        "summary": "One or two sentences that give away no secrets",
        "tags": ["2 to 5 short tags, such as mystery"],
        "language": "Code of the language you write in, such as en",
    },
    "premise": "What the story is about: the place, the mood and what is at stake. 2 to 4 "
    "sentences that give away no secrets",
    "tone": {"description": "The mood and style of the story"},
    "setting": {
        "summary": "The world in short",
        "history": [{"era": "Name of an era", "text": "What happened"}],
        "cosmology": "Gods and higher powers",
        "magic": "How magic works, and what people think of it",
        "technology": "What exists, and what does not",
        "calendar": "How time is counted, and when the story begins",
    },
    "locations": [
        {
            "name": "Name",
            "type": "continent, region, settlement, poi or dungeon",
            "parent": "Name of the larger location it is in, or empty",
            "known": True,
            "description": "What anyone can see",
            "mood": "How it feels",
            "dangers": "What can go wrong here",
            "economy": "What people live on",
            "secret": "What the players do not know",
            "visual_tags": "3 to 6 short tags in English for a picture of it, separated by "
            "commas. Only what anyone can see",
            "map": {
                "kind": "town, village, harbor, castle, tower, temple, ruin, cave, camp or "
                "other. Empty for a region",
                "terrain": "water, coast, grassland, forest, hills, mountains, swamp, desert or "
                "tundra. Empty to follow its region",
                "from": "Name of the location it is measured from. Empty for the start",
                "direction": "N, NE, E, SE, S, SW, W or NW",
                "distance": 3,
                "radius": 4,
            },
            "rumors": [
                {
                    "text": "Something people say here, for 1 or 2 places in all",
                    "truth": "What is behind it, which can be nothing",
                }
            ],
            "encounters": [
                {
                    "text": "What travellers can meet here, such as wreckers who want no "
                    "witnesses. 2 or 3 for a region, and none for most other places",
                    "weight": 1,
                }
            ],
        }
    ],
    "factions": [
        {
            "name": "Name",
            "public_front": "What everyone knows",
            "goal": "What it really wants",
            "hidden_agenda": "What it does in secret",
            "leaders": ["Name of a person"],
            "resources": "What it can use",
            "influence": 3,
            "headquarters": "Name of a location",
        }
    ],
    "start": {
        "location": "Name of the location where the story begins",
        "terrain": "coast, grassland, forest, hills, mountains, swamp, desert or tundra",
    },
    "faction_relations": [
        {
            "between": ["Name of a faction", "Name of another faction"],
            "stance": "allied, friendly, neutral, rival or war",
            "note": "What everyone knows",
            "secret": "What the players do not know",
        }
    ],
    "npcs": [
        {
            "name": "Name",
            "role": "A few words",
            "age": "Such as 45",
            "known": False,
            "disposition": "hostile, wary, neutral, friendly or allied",
            "public": "What everyone knows",
            "appearance": "What they look like",
            "visual_tags": "3 to 6 short tags in English for a picture of them, separated by "
            "commas, such as grey braid. Only what anyone can see",
            "voice": "How they talk and act",
            "location": "Name of a location",
            "factions": ["Name of a faction"],
            "secrets": {
                "motive": "What drives them",
                "betrayal": "Whom they could betray, and why. Can be empty",
                "ties": "Hidden ties to others. Can be empty",
            },
        }
    ],
    "story": {
        "main": {
            "truth": "What is really going on, in 3 to 5 sentences",
            "hook": "A small thing the players may notice, which leads there",
            "actors": ["Who, and what they want"],
            "endings": ["2 to 4 different ways it could end"],
        },
        "acts": [
            {
                "title": "Title",
                "summary": "What this act is about",
                "reveals": ["1 to 3 discoveries in order, each building on the one before"],
                "milestones": [
                    {
                        "text": "1 or 2 turning points that end the act, such as the party "
                        "finds the heir",
                        "if_failed": "What happens instead if it becomes impossible, so that "
                        "the story can go on. Names who and what it is about",
                    }
                ],
                "escalation": {
                    "trigger": "Something the players may cause that makes matters worse",
                    "effect": "What it leads to. Names who and what it is about",
                },
            }
        ],
        "clocks": [
            {
                "title": "A threat that moves on without the players",
                "goal": "What it leads to",
                "about": ["Name of a person, location or faction"],
                "pace": "slow, normal or fast",
                "steps": ["3 to 6 visible signs, the last is the event itself"],
            }
        ],
        "side_quests": [
            {
                "title": "Title",
                "known": False,
                "hook": "What the players may notice",
                "truth": "What is behind it",
                "location": "Name of a location",
            }
        ],
    },
    "players": {
        "session_zero": "What to agree on before playing",
        "character_guidance": "Which characters fit. Gives away no secrets",
        "starting_hook": "How the first scene begins",
        "backstory_ties": [
            {
                "text": "A tie between a character and the story, written to the player as you",
                "for": "Who it suits, such as a cleric",
            }
        ],
    },
}
# Of a location, what means nothing without a map.
NEEDS_WORLD = ("map", "encounters")
# What the rest of the blueprint knows an entry by, and whether the player does. These stay
# when a single entry is written again.
KEPT = ("name", "title", "era", "between", "known")


def split_entry(path: str) -> tuple[list[str], int]:
    """The keys that lead to the list of an entry, and its place there."""
    *keys, index = path.split(".")
    return keys, int(index)


def follow(value: Any, keys: list[str]) -> Any:
    for key in keys:
        value = value[key]
    return value


def is_empty(value: Any) -> bool:
    if isinstance(value, dict):
        return all(map(is_empty, value.values()))
    return value is None or value == "" or value == []


def _unfilled(form: Any, value: Any, *, growing: bool) -> Any:
    """The parts of a form that have nothing yet, and if growing also the lists of entries."""
    if is_empty(value):
        return form
    if isinstance(form, dict):
        parts = {
            key: _unfilled(item, value[key], growing=growing) for key, item in form.items()
        }
        return {key: item for key, item in parts.items() if item is not None} or None
    is_growing = growing and isinstance(form, list) and isinstance(form[0], dict)
    return form if is_growing else None


def _without(form: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: item for key, item in form.items() if key not in keys}


def form_for(request: DraftRequest) -> dict[str, Any]:
    """The form of what to write. It is empty if there is nothing left to fill in."""
    blueprint = request.blueprint
    if request.entry is not None:
        keys, index = split_entry(request.entry)
        (fields,) = follow(FORMS, keys)
        if keys == ["locations"]:
            if not blueprint.start.world:
                fields = _without(fields, *NEEDS_WORLD)
            elif blueprint.locations[index].map is not None:
                # Whatever is on the map stays there; see draft_reply.
                fields = _without(fields, "map")
        form: Any = [{key: item for key, item in fields.items() if key not in KEPT}]
        for key in reversed(keys):
            form = {key: form}
        return form
    form = {key: item for key, item in FORMS.items() if key in request.sections}
    if request.mode != "regenerate":
        written = blueprint.model_dump(mode="json", by_alias=True)
        form = _unfilled(form, written, growing=request.mode == "expand") or {}
    if "metadata" in form:
        # The name has a field of its own, so it is never what the player asked to replace.
        # Until there is one, the language is only the default.
        about = {k: v for k, v in form["metadata"].items() if k not in ("title", "language")}
        named = bool(blueprint.metadata.title)
        form["metadata"] = about if named else FORMS["metadata"]
    if "locations" in form and not blueprint.start.world:
        form["locations"] = [_without(form["locations"][0], *NEEDS_WORLD)]
    if "start" in form and (not blueprint.start.world or blueprint.start.seed is not None):
        # The player has chosen the land already, and a seed may lack another terrain.
        form["start"] = {k: v for k, v in form["start"].items() if k == "location"}
    return {key: item for key, item in form.items() if item}


def prune(value: Any, form: Any) -> Any:
    """What the form has room for, with the small liberties that LLMs take put right."""
    if isinstance(form, dict) and isinstance(value, dict):
        return {
            key: prune(value[key], item)
            for key, item in form.items()
            if value.get(key) is not None
        }
    if isinstance(form, list):
        items = value if isinstance(value, list) else [value]
        return [prune(item, form[0]) for item in items]
    if isinstance(form, str) and type(value) in (int, float):
        return str(value)  # such as an age
    return value
