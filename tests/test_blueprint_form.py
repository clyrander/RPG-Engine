"""The form for blueprints: that its table of fields says the same as the schema."""

from __future__ import annotations

import json

import pytest

from app.schemas.blueprint import Blueprint
from app.schemas.common import MATURE_RATINGS
from tests.test_blueprints import API, check, draft, make

FIELDS = "/static/js/blueprintfields.json"
SCHEMA = Blueprint.model_json_schema(by_alias=True)
# In the file, but not used by the game yet. Remove them here as they come into use.
UNUSED = {
    "style_profile",
    "locations.visual_tags",
    "locations.map",
    "locations.rumors",
    "locations.encounters",
    "npcs.visual_tags",
    "story.acts.milestones",
    "story.acts.escalation",
}
SPOILERS = {
    "locations.secret",
    "locations.rumors.truth",
    "locations.encounters",
    "factions.goal",
    "factions.hidden_agenda",
    "factions.leaders",
    "factions.resources",
    "factions.influence",
    "factions.headquarters",
    "faction_relations.secret",
    "npcs.secrets",
    "story.main",
    "story.acts",
    "story.clocks",
    "story.side_quests.truth",
}


@pytest.fixture
def table(client):
    return client.get(FIELDS).json()


def resolved(schema):
    """The schema of a value, and whether it can be null."""
    options = [item for item in schema.get("anyOf", []) if item.get("type") != "null"]
    nullable = bool(options) and len(options) < len(schema["anyOf"])
    schema = options[0] if options else schema
    if "$ref" in schema:
        schema = SCHEMA["$defs"][schema["$ref"].rsplit("/", 1)[1]]
    return schema, nullable


def compare(field, schema, path):
    schema, nullable = resolved(schema)
    kind = field["type"]
    assert bool(field.get("nullable") or field.get("optional")) == nullable, path
    if kind == "group":
        keys = [item["key"] for item in field["fields"]]
        assert len(keys) == len(set(keys)) and set(keys) == set(schema["properties"]), path
        for item in field["fields"]:
            compare(item, schema["properties"][item["key"]], f"{path}.{item['key']}")
    elif kind == "list":
        assert schema["type"] == "array" and field["noun"], path
        exactly = field.get("exactly")
        assert schema["maxItems"] == (exactly or field["max"]), path
        assert schema.get("minItems") == exactly, path
        compare(field["of"], schema["items"], path)
    elif kind == "classes":
        assert (schema["type"], schema["maxItems"]) == ("array", field["max"]), path
    elif kind == "choice":
        assert schema["enum"] == field["options"], path
    elif kind == "check":
        assert schema["type"] == "boolean", path
    elif "const" in schema:
        assert field["default"] == schema["const"], path
    elif kind == "number":
        assert schema["type"] == ("number" if field.get("step") == "any" else "integer"), path
        assert (schema["minimum"], schema["maximum"]) == (field["least"], field["most"]), path
    else:
        assert schema["type"] == "string" and kind in ("text", "area"), path
        # Tags for the rules and sizes of pictures have a pattern instead.
        if "pattern" not in schema:
            assert schema["maxLength"] == field["max"], path


def test_the_table_matches_the_schema(table):
    compare(table, SCHEMA, "blueprint")


def new_value(field):
    """As newValue() in draft.js."""
    if field["type"] == "group":
        return {
            item["key"]: None if item.get("optional") else new_value(item)
            for item in field["fields"]
        }
    if field["type"] in ("list", "classes"):
        return []
    empty = {"check": False, "text": "", "area": ""}
    return field.get("default", None if field.get("nullable") else empty.get(field["type"]))


def test_an_empty_form_is_an_empty_blueprint(client, table):
    blank = new_value(table)
    blank["metadata"]["title"] = "Veleria"
    assert blank == check(client, draft())["blueprint"]


def marked(field, mark, path=()):
    """The paths of the fields with a mark, without the numbers of entries."""
    if path and mark in field:
        yield ".".join(path)
    for item in field.get("fields", []):
        yield from marked(item, mark, (*path, item["key"]))
    if "of" in field:
        yield from marked(field["of"], mark, path)


def test_what_is_secret_or_not_used_yet_is_marked(table):
    assert set(marked(table, "unused")) == UNUSED
    assert set(marked(table, "spoiler")) == SPOILERS


def test_every_reference_can_follow_a_new_name(table):
    assert set(marked(table, "ref")) == {
        "locations.parent",
        "locations.map.from",
        "factions.leaders",
        "factions.headquarters",
        "faction_relations.between",
        "npcs.location",
        "npcs.factions",
        "story.clocks.about",
        "story.side_quests.location",
        "start.location",
    }


def test_the_page_edits_what_the_table_leaves_out(client, table):
    html = client.get("/campaigns/new").text
    top = {"metadata.title", "premise", "system_tag", "content_rating"}
    world = {"start.world", "start.terrain", "start.seed"}
    assert set(marked(table, "elsewhere")) == {"format", "schema_version"} | top | world
    assert all(f'data-path="{path}"' in html for path in top)
    # Text that is too long is refused with a message, never cut by the browser.
    assert "maxlength=" not in html.split('id="review-form"')[1].split("</form>")[0]
    script = client.get("/static/js/newcampaign.js").text
    ratings = json.loads(script.split("MATURE_RATINGS = ")[1].split(";")[0])
    assert set(ratings) == MATURE_RATINGS


def test_invalid_fields_are_listed_by_path(client):
    body = draft(npcs=[{"name": "Ada"}, {"name": "", "voice": "x" * 501}])
    error = client.post(f"{API}/validate", json=body).json()["error"]
    assert error["code"] == "validation_error"
    assert [item["path"] for item in error["issues"]] == ["npcs.1.name", "npcs.1.voice"]
    # The message is the same as before.
    lines = [f"{item['path']}: {item['message']}" for item in error["issues"]]
    assert error["message"] == "; ".join(lines)
    assert "xxx" not in json.dumps(error)


def test_a_blank_blueprint_plays_like_a_plain_campaign(game, monkeypatch):
    """The wizard makes every campaign from a blueprint, also those with nothing in them."""
    monkeypatch.setattr("app.services.turn_service._roll_dice", lambda: [10] * 10)
    monkeypatch.setattr("app.services.prompt_service._fourth_wall", list)
    preview = game.client.get("/api/world-preview", params={"terrain": "coast"}).json()
    world = {"terrain": "coast", "seed": preview["seed"]}
    plain = {"display_name": "Same", "description": "Fog", "seed": world["seed"]}
    slugs = [
        game.client.post("/api/campaigns", json=plain | {"start_terrain": "coast"}).json()["slug"],
        make(game.client, draft(metadata={"title": "Same"}, premise="Fog", start=world))["slug"],
    ]
    prompts = []
    for slug in slugs:
        body = {"client_turn_id": "turn-0001", "text": "I look around"}
        response = game.client.post(f"/api/campaigns/{slug}/turns", json=body)
        assert response.status_code == 200, response.text
        prompts.append(json.loads(game.provider.requests[-1].content)["messages"])
    assert prompts[0] == prompts[1]
