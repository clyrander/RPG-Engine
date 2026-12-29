from __future__ import annotations

import re
from typing import get_args

import pytest

from app.routers.pages import templates
from app.schemas.character import CharacterCreate, CharacterUpdate
from app.schemas.settings import ImageProvider, SettingsUpdate
from app.services.rules_engine import ABILITIES, CLASSES
from app.services.state_service import AMBIENCE_TRACKS
from app.services.world_generator import PlaceKind, Terrain


def location(client, path):
    response = client.get(path, follow_redirects=False)
    return response.headers.get("location") if response.status_code == 303 else path


def test_pages_follow_setup_and_login_state(client, settings):
    assert {location(client, p) for p in ("/", "/login")} == {"/"}
    # The wizard goes on after the account has been made.
    assert location(client, "/setup") == "/setup"
    client.cookies.clear()
    assert {location(client, p) for p in ("/", "/login", "/setup")} == {"/login"}


def test_fresh_install_goes_to_setup(anon):
    assert {location(anon, p) for p in ("/", "/login", "/setup")} == {"/setup"}


@pytest.mark.parametrize("path", ["/settings", "/campaigns/new", "/gallery"])
def test_pages_need_a_session(client, path):
    assert location(client, path) == path
    client.cookies.clear()
    assert location(client, path) == "/login"


def test_game_page_needs_a_session_and_a_campaign(client):
    client.post("/api/campaigns", json={"display_name": "Veleria"})
    assert location(client, "/play/veleria") == "/play/veleria"
    assert location(client, "/play/nope") == "/"
    html = client.get("/play/veleria").text
    assert "/static/js/app.js" in html
    assert not re.search(r"<style|\sstyle=|\son\w+=|<script(?![^>]*\ssrc=)", html)
    # These must include every module that app.js loads.
    scripts = ("ambience", "app", "api", "avatars", "bubbles", "characterform", "characters", "coins", "dom")
    scripts += ("combat", "consent", "dice3d", "drafts", "drawers", "editturn", "images", "journal", "levelup", "relationships")
    scripts += ("hexmap", "lightbox", "quests", "rest", "rules", "species", "summary", "world")
    for script in (f"{name}.js" for name in scripts):
        response = client.get(f"/static/js/{script}")
        assert response.status_code == 200
        # A missing element would stop the whole page from working.
        for element_id in re.findall(r'\$\("#([\w-]+)"\)', response.text):
            assert f'id="{element_id}"' in html, f"{script} needs #{element_id}"
    client.cookies.clear()
    assert location(client, "/play/veleria") == "/login"


def load_modules(client, name, found):
    """Collect a script and everything it imports, checking that the imports exist."""
    if name in found:
        return
    response = client.get(f"/static/js/{name}")
    assert response.status_code == 200, name
    found[name] = response.text
    for module in re.findall(r'import "\./([\w.]+)"', response.text):
        load_modules(client, module, found)
    for names, module in re.findall(r'import \{([^}]+)\} from "\./([\w.]+)"', response.text):
        load_modules(client, module, found)
        for item in filter(None, (part.strip() for part in names.split(","))):
            exported = rf"export (?:async )?(?:function|const|class) {item}\b"
            assert re.search(exported, found[module]), f"{name} needs {item} from {module}"


@pytest.mark.parametrize(
    ("path", "script"),
    [
        ("/", "campaigns.js"),
        ("/campaigns/new", "newcampaign.js"),
        ("/settings", "settings.js"),
        ("/gallery", "gallery.js"),
        ("/setup", "setup.js"),
        ("/play/veleria", "app.js"),
        ("/login", "auth.js"),
    ],
)
def test_scripts_find_their_imports_and_elements(client, path, script):
    client.post("/api/campaigns", json={"display_name": "Veleria"})
    if path == "/login":
        client.cookies.clear()
    html = client.get(path).text
    assert f'src="/static/js/{script}"' in html
    modules = {}
    load_modules(client, script, modules)
    for name, text in modules.items():
        for element_id in re.findall(r'\$\("#([\w-]+)"\)', text):
            assert f'id="{element_id}"' in html, f"{name} needs #{element_id}"


def test_help_buttons_open_their_explanation():
    source = (
        '{% from "help.html" import help %}'
        '{% call help("seed", "Seed") %}The same seed makes the same world.{% endcall %}'
    )
    html = templates.env.from_string(source).render()
    assert 'type="button"' in html and 'aria-label="Help: Seed"' in html
    assert 'popovertarget="help-seed"' in html
    assert re.search(r'<div id="help-seed"[^>]* popover>The same seed makes', html)


def test_character_form_has_every_field(client):
    client.post("/api/campaigns", json={"display_name": "Veleria"})
    html = client.get("/play/veleria").text
    names = set(re.findall(r'\sname="([\w-]+)"', html))
    # These are split over several fields, some of which are made by the script.
    split = {"abilities", "skill_proficiencies", "expertise", "save_proficiencies"}
    split |= {"spell_slots_used", "features_used"}
    fields = {*CharacterCreate.model_fields, *CharacterUpdate.model_fields} - split
    assert fields <= names
    for ability in ABILITIES:
        assert {f"ability-{ability}", f"save-{ability}", f"increase-{ability}"} <= names
    assert {"feat", "own_feat"} <= names


def test_wizard_script_finds_its_fields(client):
    html = client.get("/campaigns/new").text
    script = client.get("/static/js/partyform.js").text
    for name in re.findall(r'field\(card, "([\w-]+)"\)', script):
        assert f'data-field="{name}"' in html, name


def test_settings_form_has_every_setting(client):
    html = client.get("/settings").text
    script = client.get("/static/js/settings.js").text
    for name in SettingsUpdate.model_fields:
        assert f'name="{name}"' in html, name
        assert f'"{name}"' in script, name
    for provider in get_args(ImageProvider):
        assert f'<option value="{provider}">' in html


def test_fonts_are_self_hosted_with_their_licences(anon):
    css = anon.get("/static/css/fonts.css").text
    urls = re.findall(r'url\("([^"]+)"\)', css)
    assert len(urls) == css.count("@font-face") == 8
    for url in urls:
        assert url.startswith("../fonts/")
        response = anon.get(f"/static/fonts/{url.removeprefix('../fonts/')}")
        assert response.status_code == 200, url
        assert response.content.startswith(b"wOF2"), url
    for family in ("cinzel", "crimson-pro", "inter"):
        assert "SIL OPEN FONT LICENSE" in anon.get(f"/static/fonts/{family}-OFL.txt").text


def test_every_ambience_has_a_colour(anon):
    css = anon.get("/static/css/tavern.css").text
    assert set(re.findall(r'data-ambience="(\w+)"', css)) == AMBIENCE_TRACKS


def test_the_map_can_show_every_terrain_and_place(client):
    css = client.get("/static/css/tavern.css").text
    assert set(re.findall(r'data-terrain="(\w+)"', css)) == set(get_args(Terrain))
    client.post("/api/campaigns", json={"display_name": "Veleria"})
    html = client.get("/play/veleria").text
    marks = client.get("/static/js/hexmap.js").text.split("const MARKS = {")[1].split("}")[0]
    kinds = set(get_args(PlaceKind))
    assert set(re.findall(r"(\w+):", marks)) == kinds
    assert all(f'<option value="{kind}">' in html for kind in kinds)


def test_every_class_has_a_colour(anon):
    css = anon.get("/static/css/tavern.css").text
    assert set(re.findall(r'data-class="(\w+)"', css)) == set(CLASSES)


def png_size(content):
    assert content.startswith(b"\x89PNG\r\n\x1a\n")
    return f"{int.from_bytes(content[16:20])}x{int.from_bytes(content[20:24])}"


def test_the_app_can_be_installed(anon):
    # Browsers fetch the manifest and icons without the session cookie.
    manifest = anon.get("/static/manifest.json").json()
    assert (manifest["start_url"], manifest["scope"]) == ("/", "/")
    assert manifest["display"] == "standalone"
    assert {icon["sizes"] for icon in manifest["icons"]} == {"192x192", "512x512"}
    for icon in manifest["icons"]:
        assert png_size(anon.get(icon["src"]).content) == icon["sizes"]
    html = anon.get("/setup").text
    assert f'name="theme-color" content="{manifest["theme_color"]}"' in html


def test_setup_offers_the_providers_and_only_known_settings(client):
    html = client.get("/setup").text
    for provider in get_args(ImageProvider):
        assert f'<option value="{provider}">' in html
    forms = html.split('id="llm-form"')[1].split('data-step="summary"')[0]
    names = set(re.findall(r'\sname="(\w+)"', forms))
    assert names - {"preset"} <= set(SettingsUpdate.model_fields)


def test_pages_warn_about_a_missing_llm(client):
    client.post("/api/campaigns", json={"display_name": "Veleria"})
    for path in ("/", "/play/veleria"):
        assert 'id="llm-warning" class="notice" hidden>' in client.get(path).text


def test_login_and_setup_show_the_logo(client):
    client.cookies.clear()
    assert 'src="/static/logo.png"' in client.get("/login").text


@pytest.mark.parametrize(
    ("signed_in", "path", "count"),
    [
        (True, "/", 6),
        (True, "/campaigns/new", 6),
        (True, "/settings", 6),
        (True, "/gallery", 6),
        (True, "/setup", 7),
        (False, "/", 7),
    ],
)
def test_page_assets_exist_and_nothing_is_inline(request, signed_in, path, count):
    client = request.getfixturevalue("client" if signed_in else "anon")
    html = client.get(path).text
    # The icons, the manifest, two style sheets and a script. Setup also has the logo.
    assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
    assert len(assets) == count
    for asset in assets:
        assert client.get(asset).status_code == 200
    # The content security policy would block these.
    assert not re.search(r"<style|\sstyle=|\son\w+=|<script(?![^>]*\ssrc=)", html)
