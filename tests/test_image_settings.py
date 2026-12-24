from __future__ import annotations

import json

import httpx
import pytest

from app.db.connection import open_db
from app.db.global_db import read_settings
from app.errors import Conflict
from app.services import comfyui_workflow, settings_service

API = "/api/settings"
KEY = "sk-image-supersecret-abcd"
LOCAL = "http://localhost:8080/v1"
COMFYUI = "http://localhost:8188"
NODE = {"class_type": "CLIPTextEncode", "inputs": {"text": "%prompt%"}}
OWN_WORKFLOW = json.dumps({"1": NODE})


@pytest.fixture
def patch(client):
    def send(**changes):
        response = client.patch(API, json=changes)
        assert response.status_code == 200, response.text
        return response.json()

    return send


@pytest.fixture
def conn(client, settings):
    with open_db(settings.global_db_path) as connection:
        yield connection


# --- Saving ------------------------------------------------------------------


def test_images_are_off_and_manual_by_default(client, conn):
    result = client.get(API).json()
    assert (result["image_provider"], result["image_mode"]) == ("disabled", "manual")
    with pytest.raises(Conflict, match="image provider"):
        settings_service.get_image_generator(conn)


def test_built_in_texts_are_shown_and_restored_by_empty(client, conn, patch):
    names = settings_service.BUILT_IN_TEXTS
    defaults = {name: client.get(API).json()[name] for name in names}
    assert "%prompt%" in defaults["comfyui_workflow"]
    own = {"prompt_translator_instructions": "Write prose", "comfyui_workflow": OWN_WORKFLOW}
    assert patch(**own).items() >= own.items()
    assert patch(**dict.fromkeys(names, "")).items() >= defaults.items()
    # Saving the form unchanged does not freeze the defaults.
    patch(**own)
    patch(**defaults)
    assert not read_settings(conn).keys() & set(names)


def test_negative_prompt_can_be_emptied(patch):
    assert patch(image_mode="automatic")["image_negative_prompt"]
    assert patch(image_negative_prompt="")["image_negative_prompt"] == ""


@pytest.mark.parametrize(
    "body",
    [
        {"image_provider": "other"},
        {"image_mode": "always"},
        {"image_size": "big"},
        {"image_size": "10x10"},
        {"image_size": "1024x1024\n1"},
        {"image_size": "1٠٢٤x1024"},
        {"image_base_url": "http://user:hunter2@host/v1"},
        {"comfyui_base_url": "ftp://hunter2"},
        {"image_api_key": "hunter2 x"},
        {"image_prompt_prefix": "x" * 4001},
        {"comfyui_workflow": "hunter2"},
        {"comfyui_workflow": "[]"},
        {"comfyui_workflow": '{"nodes": [], "links": []}'},
        {"comfyui_workflow": '{"1": {"class_type": "X", "inputs": {"text": "fixed"}}}'},
        {"comfyui_workflow": '{"1": {"class_type": "%prompt%", "inputs": {}}}'},
        {"comfyui_workflow": OWN_WORKFLOW.replace('"%prompt%"', '"%prompt%", "a": NaN')},
        {"comfyui_workflow": OWN_WORKFLOW.replace("%prompt%", "%prompt% \\ud800")},
        {"comfyui_workflow": "[" * 100_000},
        {"comfyui_workflow": OWN_WORKFLOW.replace('"%prompt%"', "[" * 30 + "1" + "]" * 30)},
    ],
    ids=lambda body: next(iter(body)),
)
def test_invalid_settings_are_rejected_without_echoing_them(client, body):
    response = client.patch(API, json=body)
    assert response.status_code == 422, response.text
    assert "hunter2" not in response.text


def test_size_is_normalised_and_can_be_left_to_the_provider(patch):
    assert patch(image_size=" 1024X768 ")["image_size"] == "1024x768"
    assert patch(image_size="")["image_size"] == ""


# --- Using them --------------------------------------------------------------


def test_image_key_is_masked_and_follows_its_server(client, conn, patch):
    patch(custom_base_url="http://localhost:11434/v1", custom_api_key="another-long-key")
    result = patch(image_base_url=LOCAL, image_api_key=KEY)
    assert result["image_api_key"] == {"configured": True, "last_four": "abcd"}
    assert KEY not in client.get(API).text
    connection = settings_service.get_image_connection(conn, "custom")
    assert (connection.base_url, connection.api_key) == (LOCAL, KEY)
    assert KEY not in repr(connection)

    assert patch(image_base_url=f"{LOCAL}/other")["image_api_key"]["configured"]
    result = patch(image_base_url="http://evil.example/v1")
    assert not result["image_api_key"]["configured"]
    # The text provider has a key and an address of its own.
    assert result["custom_api_key"]["configured"]


@pytest.mark.parametrize(
    ("changes", "missing"),
    [
        ({"image_provider": "openrouter", "image_model": "m"}, "OpenRouter API key"),
        ({"image_provider": "openrouter", "openrouter_api_key": KEY}, "image model"),
        ({"image_provider": "custom", "image_model": "m"}, "address of the image server"),
        ({"image_provider": "comfyui", "image_model": "m"}, "address of ComfyUI"),
        ({"image_provider": "comfyui", "comfyui_base_url": COMFYUI}, "image model"),
    ],
)
def test_missing_settings_are_named(conn, patch, changes, missing):
    patch(**changes)
    with pytest.raises(Conflict, match=missing):
        settings_service.get_image_generator(conn)


def test_workflow_with_its_own_model_needs_no_other(conn, patch):
    patch(image_provider="comfyui", comfyui_base_url=COMFYUI, comfyui_workflow=OWN_WORKFLOW)
    connection, options = settings_service.get_image_generator(conn)
    assert (connection.provider, connection.api_key) == ("comfyui", None)
    assert options.workflow == {"1": NODE}


def test_translator_falls_back_to_the_dungeon_master(conn, patch):
    with pytest.raises(Conflict, match="Dungeon Master model"):
        settings_service.get_prompt_translator(conn)
    patch(llm_model="dm/model", openrouter_api_key=KEY, prompt_translator_provider="custom")
    connection, model, instructions = settings_service.get_prompt_translator(conn)
    assert (connection.provider, model) == ("openrouter", "dm/model")
    assert instructions == settings_service.TRANSLATOR_INSTRUCTIONS

    patch(
        prompt_translator_model="local",
        prompt_translator_instructions="Tags only",
        custom_base_url=LOCAL,
    )
    connection, model, instructions = settings_service.get_prompt_translator(conn)
    assert (connection.base_url, model, instructions) == (LOCAL, "local", "Tags only")


@pytest.mark.parametrize(
    ("provider", "url", "reply"),
    [
        ("custom", f"{LOCAL}/models", {"data": [{"id": "b"}, {"id": "a"}]}),
        ("comfyui", f"{COMFYUI}/models/checkpoints", ["b", "a"]),
        (
            "openrouter",
            "https://openrouter.ai/api/v1/images/models",
            {"data": [{"id": "b"}, {"id": "a"}]},
        ),
    ],
)
def test_image_models_are_listed(client, patch, image_server, provider, url, reply):
    patch(image_base_url=LOCAL, comfyui_base_url=COMFYUI)
    image_server.reply = httpx.Response(200, json=reply)
    response = client.get(f"{API}/image-models?provider={provider}")
    assert response.json() == {"models": ["a", "b"]}
    assert [str(request.url) for request in image_server.requests] == [url]


def test_image_models_need_a_session_and_an_address(client, image_server):
    assert client.get(f"{API}/image-models?provider=comfyui").status_code == 409
    assert client.get(f"{API}/image-models?provider=disabled").status_code == 422
    client.cookies.clear()
    assert client.get(f"{API}/image-models?provider=comfyui").status_code == 401
    assert image_server.requests == []


def test_placeholders_keep_their_type_and_cannot_change_the_workflow():
    node = {"class_type": "X", "inputs": {"seed": "%seed%", "text": "a %prompt% %seed%"}}
    workflow = comfyui_workflow.parse(json.dumps({"1": node}))
    values = dict.fromkeys(comfyui_workflow.PLACEHOLDERS, "")
    values |= {"seed": 7, "prompt": 'x", "seed": "%model%', "model": "secret"}
    filled = comfyui_workflow.fill(workflow, values)
    assert filled["1"]["inputs"] == {"seed": 7, "text": 'a x", "seed": "%model% 7'}
    assert workflow["1"] == node
