"""That the forms the LLM fills in say the same as the schema and the page."""

from __future__ import annotations

import json
from typing import get_args

from app.schemas.blueprint import ENTRY_LISTS, Section
from app.services.draft_forms import FORMS
from tests.test_blueprint_form import SCHEMA, UNUSED, resolved

# The player's own choices, and what follows from them.
OWN = {
    "format",
    "schema_version",
    "system_tag",
    "content_rating",
    "metadata.author",
    "tone.lines",
    "tone.veils",
    "players.house_rules",
    "players.classes",
    "players.species",
    "start.world",
    "start.seed",
    "style_profile",
}
# Meant for imported maps, as an LLM is better at directions than at coordinates.
IMPORTED = {"locations.map.at"}


def left_out(form, schema, path=()):
    """The fields that the form does not have. One that the schema lacks is an error."""
    schema, _ = resolved(schema)
    if schema["type"] == "array":
        assert isinstance(form, list) and len(form) >= 1, path
        yield from left_out(form[0], schema["items"], path)
    elif schema["type"] == "object":
        assert set(form) <= set(schema["properties"]), path
        for key, item in schema["properties"].items():
            if key in form:
                yield from left_out(form[key], item, (*path, key))
            else:
                yield ".".join((*path, key))
    elif "enum" in schema:
        assert all(option in form for option in schema["enum"]), path


def test_every_field_is_drafted_or_left_out_on_purpose():
    assert set(left_out(FORMS, SCHEMA)) == OWN | UNUSED | IMPORTED
    assert tuple(FORMS) == get_args(Section)


def entry_lists(form, path=()):
    for key, item in form.items():
        if isinstance(item, dict):
            yield from entry_lists(item, (*path, key))
        elif isinstance(item, list) and isinstance(item[0], dict):
            yield ".".join((*path, key))


def test_every_list_of_entries_can_be_drafted_one_by_one():
    assert set(entry_lists(FORMS)) == set(ENTRY_LISTS)


def listed(script, name):
    text = script.split(f"const {name} = [")[1].split("]")[0]
    return json.loads(f"[{text.strip().rstrip(',')}]")


def test_the_page_offers_the_same_parts(client):
    form = client.get("/static/js/blueprintform.js").text
    assert set(listed(form, "SECTIONS")) == set(FORMS)
    assert set(listed(form, "ENTRY_LISTS")) == set(ENTRY_LISTS)
    quick = client.get("/static/js/draftai.js").text
    halves = listed(quick, "WORLD") + listed(quick, "CAST")
    assert sorted(halves) == sorted(FORMS)
