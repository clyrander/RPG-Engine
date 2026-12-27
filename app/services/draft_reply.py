"""Put what the LLM wrote into a blueprint. No database or network access here.

Unlike the author's own text, that of the LLM can be shortened or left out if it does not fit.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.errors import LlmError
from app.schemas.blueprint import SCHEMA_VERSION, DraftBlueprint, DraftRequest
from app.services import blueprint_check
from app.services.draft_forms import KEPT, follow, form_for, is_empty, prune, split_entry
from app.services.names import name_key

HEAD = {"format": "rpg-engine-campaign", "schema_version": SCHEMA_VERSION}
# Leaving something out can make what is around it invalid, but never for this many levels.
MAX_ROUNDS = 10
# Longer texts than this are prose, where a cut has to show.
MAX_NAME = 120
_GONE = object()

Json = dict[str, Any]


# --- Making it valid ---------------------------------------------------------


def shorten(text: str, limit: int) -> str:
    """Cut a text after a sentence if that keeps most of it, or else after a word."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[: limit + 1]
    end = max(cut.rfind(mark) for mark in (". ", "! ", "? "))
    if end >= limit // 2:
        return cut[: end + 1]
    mark = "…" if limit > MAX_NAME else ""
    cut = text[: limit + 1 - len(mark)]
    return f"{(cut.rpartition(' ')[0] or cut[:-1]).rstrip(' ,;:')}{mark}"


def _fix(root: Json, error: Any) -> None:
    """Shorten or leave out the one value that an error is about."""
    kind, place = error["type"], error["loc"]
    if kind == "missing":
        # An entry is nothing without its name.
        kind, place = "useless", place[:-1]
    if not place:
        raise LlmError("The draft could not be read. Try again")
    *way, last = place
    try:
        holder = follow(root, way)
        value = holder[last]
    except (LookupError, TypeError):
        return  # already left out, with something around it
    if value is _GONE:
        return
    if kind == "string_too_long":
        holder[last] = shorten(value, error["ctx"]["max_length"])
    elif kind == "too_long":
        holder[last] = value[: error["ctx"]["max_length"]]
    elif kind == "literal_error" and isinstance(value, str) and value != value.lower():
        holder[last] = value.lower()
    else:
        holder[last] = _GONE


def _sweep(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _sweep(item) for key, item in value.items() if item is not _GONE}
    if isinstance(value, list):
        return [_sweep(item) for item in value if item is not _GONE]
    return value


def _valid(value: Json) -> DraftBlueprint:
    for _ in range(MAX_ROUNDS):
        try:
            return DraftBlueprint.model_validate(value)
        except ValidationError as exc:
            for error in exc.errors(include_url=False, include_input=False):
                _fix(value, error)
            value = _sweep(value)
    raise LlmError("The draft could not be read. Try again")


# --- Adding it to what is there ----------------------------------------------


def _key(entry: Json) -> Any:
    """What tells an entry apart from the others in its list. Empty if nothing does."""
    if "between" in entry:
        pair = frozenset(map(name_key, entry["between"]))
        return pair if len(pair) == 2 and "" not in pair else ""
    field = next((name for name in ("name", "title", "era", "text") if name in entry), None)
    return name_key(entry[field]) if field else ""


def _is_sound(path: str, entry: Json) -> bool:
    """Whether a campaign could be made with it; see blueprint_check."""
    needs = {"story.main": ("truth", "hook"), "story.clocks": ("goal", "steps")}.get(path, ())
    if path == "story.side_quests" and not entry.get("known"):
        needs = ("hook", "truth")
    return all(entry.get(field) for field in needs)


def _additions(path: str, entries: list[Json], taken: set[Any]) -> list[Json]:
    found = []
    for entry in entries:
        key = _key(entry)
        if key and key not in taken and _is_sound(path, entry):
            taken.add(key)
            found.append(entry)
    return found


def _rewritten(old: Json, new: Json, form: Json) -> Json:
    """An entry written again. What is never drafted stays, and so does a place on the map."""
    kept = {key: value for key, value in old.items() if key not in form}
    if old.get("map") is not None:
        kept["map"] = old["map"]
    return {**new, **kept}


def _merge(path: str, old: Any, new: Any, form: Any, mode: str) -> Any:
    """The new value of a part. What the LLM left out stays as it was."""
    if is_empty(new) or (path == "locations.map" and old is not None):
        # A place on the map is never moved, nor half of its position filled in.
        return old
    if isinstance(form, dict):
        if old is None:
            return new if _is_sound(path, new) else None
        parts = {
            key: _merge(f"{path}.{key}", old[key], new[key], item, mode)
            for key, item in form.items()
            if key in new
        }
        return {**old, **parts}
    if isinstance(form, list) and isinstance(form[0], dict):
        if mode == "regenerate":
            before = {_key(entry): entry for entry in old}
            written = _additions(path, new, set())
            return [_rewritten(before.get(_key(it), {}), it, form[0]) for it in written] or old
        found = {_key(entry): entry for entry in new}
        filled = [_merge(path, entry, found.get(_key(entry)), form[0], mode) for entry in old]
        return filled + _additions(path, new, {_key(entry) for entry in old})
    return new if mode == "regenerate" or is_empty(old) else old


def _tidy_pins(blueprint: DraftBlueprint, before: DraftBlueprint) -> None:
    """Leave out what a new place on the map has no use for, as LLMs like to fill in every field."""
    placed = {name_key(item.name) for item in before.locations if item.map}
    start = name_key(blueprint.start.location)
    for item in blueprint.locations:
        key, pin = name_key(item.name), item.map
        if pin is None or key in placed:
            continue
        if item.type != "region":
            pin.radius = None
        if key == start:
            pin.from_ = pin.direction = pin.distance = None
        if is_empty(pin.model_dump()):
            item.map = None


def _open_circles(blueprint: DraftBlueprint, before: DraftBlueprint) -> None:
    """Take places out of each other if the LLM put them inside themselves, and off the map if
    it measured them from themselves."""
    old = {name_key(item.name): item for item in before.locations}
    errors, _ = blueprint_check.review(blueprint)
    for issue in errors:
        section, _, rest = issue.path.partition(".")
        if section != "locations":
            continue
        place = blueprint.locations[int(rest.partition(".")[0])]
        known = old.get(name_key(place.name))
        if rest.endswith(".parent") and (known is None or known.parent != place.parent):
            place.parent = ""
        elif rest.endswith(".map.from") and (known is None or known.map is None):
            place.map = None


def _dump(blueprint: DraftBlueprint, *, only_set: bool = False) -> Json:
    return blueprint.model_dump(mode="json", by_alias=True, exclude_unset=only_set)


def _with_entry(request: DraftRequest, written: Json, form: Json) -> Json:
    """The blueprint with one entry replaced."""
    keys, index = split_entry(request.entry or "")
    path, merged = ".".join(keys), _dump(request.blueprint)
    entries = follow(merged, keys)
    kept = {key: entries[index][key] for key in KEPT if key in entries[index]}
    try:
        first = follow(written, keys)[0]
        # Checked together with its name, as it is nothing without it.
        part: Any = [{**first, **kept}] if not is_empty(first) else []
    except (LookupError, TypeError):
        part = []
    for key in reversed(keys):
        part = {key: part}
    found = follow(_dump(_valid({**HEAD, **part}), only_set=True), keys)
    if not found:
        raise LlmError("The draft had nothing that could be used. Try again")
    fields = follow(form, keys)[0]
    entries[index] = _merge(path, entries[index], found[0], fields, request.mode)
    return merged


def _with_sections(request: DraftRequest, written: Json, form: Json) -> Json:
    old = _dump(request.blueprint)
    about = request.blueprint.metadata
    if not about.title and about.language == "en":
        old["metadata"]["language"] = ""  # only the default, so it can be replaced
    new = _dump(_valid({**HEAD, **written}), only_set=True)
    parts = {
        key: _merge(key, old[key], new[key], item, request.mode)
        for key, item in form.items()
        if key in new
    }
    merged = {**old, **parts}
    merged["metadata"]["language"] = merged["metadata"]["language"] or about.language
    return merged


def apply(request: DraftRequest, reply: Json) -> tuple[DraftBlueprint, list[str]]:
    """The blueprint with what the LLM wrote, and the sections that changed."""
    form = form_for(request)
    combine = _with_sections if request.entry is None else _with_entry
    # Checked again, as lists may have grown too long. New entries are last, so only they go.
    blueprint = _valid(combine(request, prune(reply, form), form))
    _tidy_pins(blueprint, request.blueprint)
    _open_circles(blueprint, request.blueprint)
    old, new = _dump(request.blueprint), _dump(blueprint)
    sections = [key for key in form if new[key] != old[key]]
    if not sections:
        raise LlmError("The draft had nothing new that could be used. Try again")
    return blueprint, sections
