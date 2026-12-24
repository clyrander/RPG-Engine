from __future__ import annotations

import re

import pytest


def location(client, path):
    response = client.get(path, follow_redirects=False)
    return response.headers.get("location") if response.status_code == 303 else path


def test_pages_follow_setup_and_login_state(client, settings):
    assert {location(client, p) for p in ("/", "/login", "/setup")} == {"/"}
    client.cookies.clear()
    assert {location(client, p) for p in ("/", "/login", "/setup")} == {"/login"}


def test_fresh_install_goes_to_setup(anon):
    assert {location(anon, p) for p in ("/", "/login", "/setup")} == {"/setup"}


@pytest.mark.parametrize("signed_in", [True, False])
def test_page_assets_exist_and_nothing_is_inline(request, signed_in):
    client = request.getfixturevalue("client" if signed_in else "anon")
    html = client.get("/").text
    assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
    assert len(assets) == 2
    for asset in assets:
        assert client.get(asset).status_code == 200
    # The content security policy would block these.
    assert not re.search(r"<style|\sstyle=|\son\w+=|<script(?![^>]*\ssrc=)", html)
