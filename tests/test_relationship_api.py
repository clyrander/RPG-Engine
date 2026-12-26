from __future__ import annotations

import pytest

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}


@pytest.fixture
def add(call):
    def send(name="Mira", *, status=201, **values):
        return call("POST", "/relationships", {"name": name, **values}, status=status)

    return send


def test_player_can_edit_relationships(call, add):
    item = add(" Mira ", score=7)
    assert (item["name"], item["toward"], item["bond"], item["label"]) == ("Mira", None, 7, "Allied")
    path = f"/relationships/{item['id']}"
    changed = call("PATCH", path, {"score": -3})
    assert (changed["score"], changed["label"]) == (-3, "Wary")
    assert call("GET", "/state")["relationships"] == [changed]
    call("DELETE", path, status=204)
    assert call("GET", "/state")["relationships"] == []


def test_setting_a_score_clears_the_mood(game, call):
    game.answer("Fog.", relationship_updates=[{"name": "Mira", "delta": 2}])
    game.play()
    (item,) = call("GET", "/state")["relationships"]
    changed = call("PATCH", f"/relationships/{item['id']}", {"score": 5})
    assert (changed["bond"], changed["mood"]) == (5, 0)


def test_memories_can_be_added_and_deleted(call, add):
    item, other = add(), add("Bo")
    path = f"/relationships/{item['id']}/events"
    changed = call("POST", path, {"text": " Shared a secret "}, status=201)
    (event,) = changed["events"]
    assert (event["kind"], event["text"], changed["score"]) == ("major", "Shared a secret", 0)
    call("DELETE", f"/relationships/{other['id']}/events/{event['id']}", status=404)
    call("DELETE", f"{path}/{event['id']}", status=204)
    assert call("GET", "/state")["relationships"][0]["events"] == []


def test_impossible_relationships_are_refused(call, add):
    body = {"name": "Örjan", "class_name": "Bard", "abilities": ABILITIES}
    call("POST", "/characters", body, status=201)
    add(toward="Bo")
    add("MIRA", toward="bo", status=409)
    add("Bo", toward="bo", status=409)
    add("party", status=409)
    # The only player character is the party.
    add("Örjan", status=409)
    # The player may decide what their own character feels.
    assert add("Örjan", toward="Mira", score=3)["toward"] == "Mira"


# --- The prompt --------------------------------------------------------------


def section(game, title):
    """The lines of a list in the prompt, or None if it is missing."""
    _, found, rest = game.prompt().partition(f"\n{title}:\n")
    return rest.split("\n\n")[0].splitlines() if found else None


def test_prompt_has_details_only_for_those_present(game, call, add):
    mira = add(score=5)
    event = {"text": "Was rescued"}
    call("POST", f"/relationships/{mira['id']}/events", event, status=201)
    add("Baron", score=-8)
    add(toward="Baron", score=-4)
    game.play(text="I greet Mira")
    assert section(game, "Relationships") == [
        "- Mira toward the party: +5 Friendly. Never forgets: Was rescued"
    ]
    # Someone who returns later must not be treated as a stranger. Those mentioned come last,
    # as the end of a list that is too long is kept.
    assert section(game, "Known characters") == ["- Baron: Hostile", "- Mira: Friendly"]

    game.play("turn-0002", text="I ask about the baron")
    assert section(game, "Relationships") == [
        "- Mira toward Baron: -4 Wary",
        "- Mira toward the party: +5 Friendly. Never forgets: Was rescued",
        "- Baron toward the party: -8 Hostile",
    ]


def test_people_leave_the_details_when_they_are_no_longer_mentioned(game, add):
    add(score=5)
    game.play(text="I greet Mira")
    for number in (2, 3):
        game.play(f"turn-000{number}", text="I walk on")
        assert section(game, "Relationships") is not None
    game.play("turn-0004", text="I walk on")
    assert section(game, "Relationships") is None


def test_companions_are_always_present(game, call, add):
    body = {"name": "Mira", "role": "companion", "class_name": "Bard", "abilities": ABILITIES}
    call("POST", "/characters", body, status=201)
    add(score=1)
    game.play()
    assert section(game, "Relationships") == ["- Mira toward the party: +1 Neutral"]


def test_many_relationships_stay_within_the_limit(game, call, add):
    names = [f"Guard{number:02}" for number in range(40)]
    for number, name in enumerate(names):
        item = add(name, score=number % 10)
        event = {"text": "x" * 250}
        call("POST", f"/relationships/{item['id']}/events", event, status=201)
    game.play(text=" ".join(names))
    lines = section(game, "Relationships")
    assert 0 < len("\n".join(lines)) <= 3000
    # The strongest feelings are the ones that are kept.
    scores = [int(line.split(": ")[1].split()[0]) for line in lines]
    strongest = sorted(number % 10 for number in range(40))[-len(lines) :]
    assert scores == strongest
