"""Structured replies of the prompt translator, and who they are about."""

from __future__ import annotations

import json

import pytest

from app.errors import LlmError
from app.schemas.scene_image import ScenePrompt
from app.services.image_cast import (
    COLUMNS,
    GRID_SIX,
    MAX_ANCHORS,
    MAX_APPEARANCE,
    MAX_LORAS,
    ROW_FIVE,
    ROW_FOUR,
    SIDE_BY_SIDE,
    STACKED,
    CastEntry,
    Lora,
    choose_loras,
    flatten,
    gear_in,
    left_out,
    regional,
    resolve,
    sanitize,
    strip_labels,
    strip_partner,
    tone_down,
    with_available,
    without_crowd,
    without_gear,
    without_talked_of,
)
from app.services.llm_parser import parse_scene

LORA = Lora("elara_v1.safetensors", "elara_char", 0.8)
CAST = [
    CastEntry("woman A", 3, "Elf, silver hair. Usually wears: green cloak.", LORA),
    CastEntry("man B", None, "burned hands"),
]
REPLY = {
    "count": "1girl, 1boy",
    "rating": "explicit",
    "scene": {"place": "stone quay", "lighting": "moonlight", "mood": None},
    "characters": [
        {"id": "Woman A", "action": "holding lantern"},
        {"id": "man B", "action": "sitting"},
        {"id": "guard", "action": "old guard, spear"},
    ],
}


def scene(**changes) -> ScenePrompt:
    return ScenePrompt.model_validate(REPLY | changes)


def test_labels_are_matched_to_the_cast():
    elara, man, guard = resolve(scene(), CAST)
    assert (elara.character_id, elara.lora, elara.appearance) == (3, LORA, "Elf, silver hair.")
    assert (man.character_id, man.lora, man.appearance) == (None, None, "burned hands")
    assert (guard.character_id, guard.lora, guard.appearance) == (None, None, "")


def test_flattened_prompt_describes_everyone_without_trigger_words():
    line = flatten(scene(), resolve(scene(), CAST), rating="explicit")
    assert line == (
        "1girl, 1boy, rating:explicit, Elf, silver hair., holding lantern, burned hands, "
        "sitting, old guard, spear, stone quay, moonlight"
    )


def test_a_loaded_lora_gives_its_trigger_word_and_the_appearance():
    characters = resolve(scene(), CAST)
    line = flatten(scene(), characters, rating="explicit", loaded={LORA.name})
    assert "elara_char, Elf, silver hair., holding lantern, burned hands, sitting" in line
    assert "green cloak" not in line


def test_a_clothed_kiss_keeps_everyone_dressed():
    people = [
        {"id": "woman A", "clothing": "clothed, white robe", "action": "kissing"},
        {"id": "man B", "clothing": "clothed, leather coat", "action": "embracing"},
    ]
    reply = scene(rating="sensitive", characters=people)
    line = flatten(reply, resolve(reply, CAST), rating="explicit", loaded={LORA.name})
    assert line == (
        "1girl, 1boy, rating:sensitive, elara_char, Elf, silver hair., clothed, white robe, "
        "kissing, burned hands, clothed, leather coat, embracing, stone quay, moonlight"
    )


def test_the_appearance_beside_a_trigger_word_is_cut_short():
    cast = [CastEntry("woman A", 1, ", ".join(["freckles"] * 100), LORA)]
    line = flatten(scene(), resolve(scene(), cast), rating="explicit", loaded={LORA.name})
    anchors = line.split("elara_char, ")[1].split(", holding lantern")[0]
    assert len(anchors) <= MAX_ANCHORS
    assert set(anchors.split(", ")) == {"freckles"}


def test_without_a_trigger_word_the_appearance_stays():
    cast = [CastEntry("woman A", 3, "silver hair", Lora("a.safetensors", None, 0.8))]
    line = flatten(scene(), resolve(scene(), cast), rating="explicit", loaded={"a.safetensors"})
    assert "silver hair" in line


@pytest.mark.parametrize(
    ("name", "server", "weight", "expected"),
    [
        ("a.safetensors", ["a.safetensors"], 0.8, "a.safetensors"),
        ("people/a.safetensors", ["people\\a.safetensors"], 0.8, "people\\a.safetensors"),
        ("a.safetensors", ["b.safetensors"], 0.8, None),
        ("a.safetensors", [], 0.8, None),
        ("a.safetensors", ["a.safetensors"], 0, None),
    ],
)
def test_only_loras_that_can_be_loaded_are_kept(name, server, weight, expected):
    cast = [CastEntry("woman A", 3, "silver hair", Lora(name, "elara_char", weight))]
    (entry,) = with_available(cast, server)
    assert (entry.lora and entry.lora.name) == expected
    assert (entry.label, entry.appearance) == ("woman A", "silver hair")


def test_six_loras_at_most_and_each_file_once():
    # The first two share a file, so eight people have seven files.
    files = [0, 0, 1, 2, 3, 4, 5, 6]
    cast = [
        CastEntry(f"woman {n}", n, f"look {n}", Lora(f"{file}.safetensors", f"word{file}", 0.8))
        for n, file in enumerate(files)
    ]
    people = [{"id": entry.label, "action": "standing"} for entry in cast]
    reply = scene(characters=people)
    characters = resolve(reply, cast)
    loras = choose_loras(characters)
    assert [lora.name for lora in loras] == [f"{n}.safetensors" for n in range(MAX_LORAS)]

    loaded = {lora.name for lora in loras}
    line = flatten(reply, characters, rating="general", loaded=loaded)
    assert "word5" in line and "look 7" in line
    assert "word6" not in line and "look 6" in line


@pytest.mark.parametrize(
    ("campaign", "wanted", "tag"),
    [
        ("general", "explicit", "general"),
        ("sensitive", "questionable", "general"),
        ("general", "sensitive", "general"),
        ("sensitive", "sensitive", "general"),
        ("nsfw", "sensitive", "sensitive"),
        ("explicit", "rating:sensitive", "sensitive"),
        ("nsfw", "rating:questionable", "questionable"),
        ("explicit", "extreme", "general"),
        ("explicit", "", "general"),
    ],
)
def test_the_campaign_limits_the_rating(campaign, wanted, tag):
    line = flatten(scene(rating=wanted), [], rating=campaign)
    assert line.split(", ")[2] == f"rating:{tag}"


def test_a_long_appearance_is_cut_at_a_tag():
    cast = [CastEntry("woman A", 1, ", ".join(["freckles"] * 100), LORA)]
    appearance = resolve(scene(), cast)[0].appearance
    assert len(appearance) <= MAX_APPEARANCE and appearance.endswith("freckles")


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps(REPLY),
        f"<think>{{\"characters\": []}}</think>```json\n{json.dumps(REPLY)}\n```",
        json.dumps(REPLY)[:-1] + ",}",
    ],
)
def test_structured_replies_are_read(raw):
    assert parse_scene(raw) == scene()


@pytest.mark.parametrize("raw", ["1girl, fog", "{fog, mist}, quay", "<think>{\"a\": 1}"])
def test_a_line_of_tags_is_not_structured(raw):
    assert parse_scene(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps(REPLY)[:60],
        '{"prompt": "fog"}',
        '{"characters": "woman A"}',
        '{"characters": []}',
    ],
)
def test_broken_json_is_refused(raw):
    with pytest.raises(LlmError):
        parse_scene(raw)


# --- Regional prompts --------------------------------------------------------

KAELEN = Lora("kaelen.safetensors", "kaelen_char", 0.8)
PAIR = [
    CastEntry("woman A", 1, "silver hair, blue eyes", LORA),
    CastEntry("man B", 2, "black hair, blue eyes", KAELEN),
]
LOADED = {LORA.name, KAELEN.name}


def split(*actions, cast=PAIR, **changes):
    people = [
        {"id": entry.label, "clothing": f"clothes {number}", "action": action}
        for number, (entry, action) in enumerate(zip(cast, actions, strict=True))
    ]
    # Below the ratings at which two who touch are not split.
    reply = scene(characters=people, **{"rating": "sensitive"} | changes)
    return regional(reply, resolve(reply, cast), rating="explicit", loaded=LOADED)


def boxes(prompt):
    return tuple((zone.left, zone.top, zone.right, zone.bottom) for zone in prompt.zones)


def test_the_people_are_split_from_the_rest_of_the_picture():
    prompt = split("holding lantern of woman A", "sitting")
    assert prompt.base == "1girl, 1boy, rating:sensitive, stone quay, moonlight"
    assert [zone.text for zone in prompt.zones] == [
        "1girl, elara_char, silver hair, blue eyes, clothes 0, holding lantern of woman",
        "1boy, kaelen_char, black hair, blue eyes, clothes 1, sitting",
    ]
    assert boxes(prompt) == SIDE_BY_SIDE


@pytest.mark.parametrize("upper", ["riding", "Straddling him", "on top", "on_top, kissing"])
@pytest.mark.parametrize("first", [True, False])
def test_one_above_the_other_is_split_from_top_to_bottom(upper, first):
    actions = (upper, "lying on back") if first else ("lying on back", upper)
    prompt = split(*actions)
    assert boxes(prompt) == STACKED
    # The one above comes first, whatever the order of the reply.
    start = "1girl, elara_char" if first else "1boy, kaelen_char"
    assert prompt.zones[0].text.startswith(start)


@pytest.mark.parametrize(
    "actions",
    [
        ("riding a horse", "standing"),
        ("lying", "lying"),
        ("overriding, lying", "lying"),
        ("straddling", "on top, lying"),
        ("lying on top of blanket", "sitting"),
    ],
)
def test_without_clear_stacking_two_are_side_by_side(actions):
    assert boxes(split(*actions)) == SIDE_BY_SIDE


@pytest.mark.parametrize(
    ("upper", "lower"),
    [
        ("meeting his thrusts", "thrusting up against female"),
        ("arching back", "thrusting from beneath"),
        ("meeting her thrusts", "from_below"),
        ("arching her back", "lying flat on his back"),
        ("riding male", "thrusting up"),
        ("straddling", "on back"),
        ("on top of male", "(on back:1.2)"),
    ],
)
@pytest.mark.parametrize("swapped", [True, False])
def test_stacked_poses_are_split_from_top_to_bottom(upper, lower, swapped):
    prompt = split(*((lower, upper) if swapped else (upper, lower)))
    assert boxes(prompt) == STACKED
    # The man has the upper action when swapped.
    assert prompt.zones[0].text.startswith("1boy" if swapped else "1girl")


@pytest.mark.parametrize("pose", ["cowgirl position", "reverse cowgirl"])
@pytest.mark.parametrize("hers", [True, False])
def test_the_woman_is_above_in_a_cowgirl_pose_whoever_it_is_said_of(pose, hers):
    prompt = split(*((pose, "holding hips") if hers else ("holding hips", pose)))
    assert boxes(prompt) == STACKED
    assert prompt.zones[0].text.startswith("1girl")


@pytest.mark.parametrize(
    "actions",
    [
        ("arching back", "standing"),
        ("meeting his thrusts", "hand on back"),
        ("arching back", "view from below"),
        ("cowgirl hat", "sitting"),
        ("riding", "carrying a bag on back of horse"),
        ("arching back, on back", "arching back, on back"),
    ],
)
def test_unclear_poses_stay_side_by_side(actions):
    assert boxes(split(*actions)) == SIDE_BY_SIDE


def test_the_one_on_top_of_someone_on_their_back_may_be_the_man():
    prompt = split("on back, arching back", "on top")
    assert boxes(prompt) == STACKED
    assert prompt.zones[0].text.startswith("1boy")


def test_a_bedroom_scene_keeps_each_to_their_own_part():
    prompt = split("arching back, meeting his thrusts", "thrusting up against female")
    assert boxes(prompt) == STACKED
    assert [zone.text for zone in prompt.zones] == [
        "1girl, elara_char, silver hair, blue eyes, clothes 0, arching back, "
        "meeting his thrusts",
        "1boy, kaelen_char, black hair, blue eyes, clothes 1, thrusting up",
    ]


def test_without_a_known_gender_there_is_no_solo_count():
    cast = [CastEntry("person A", 1, "silver hair"), CastEntry("person B", 2, "kvinna")]
    prompt = split("standing", "sitting", cast=cast)
    assert [zone.text.split(", ")[0] for zone in prompt.zones] == ["silver hair", "kvinna"]


def test_the_single_line_still_says_who_it_is_done_with():
    people = [{"id": "man B", "action": "thrusting up against female"}]
    reply = scene(characters=people)
    assert "against female" in flatten(reply, resolve(reply, PAIR), rating="explicit")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("thrusting up against female", "thrusting up"),
        ("thrusting_up_against_female", "thrusting_up"),
        ("leaning against male, fog", "leaning, fog"),
        ("with female", ""),
        ("with male, sitting", "sitting"),
        ("on top of male", "on top"),
        ("lying beneath male", "lying"),
        ("moving with the woman while gasping", "moving while gasping"),
        ("thrusting from behind female", "thrusting from behind"),
        ("riding male", "riding"),
        ("hugging female", "hugging"),
        ("(against female:1.2), fog", "fog"),
        ("(riding male:1.2)", "(riding:1.2)"),
        # About themselves, or not at the end of what is said.
        ("with female guard", "with female guard"),
        ("female focus, standing man", "female focus, standing man"),
        ("holding mandolin", "holding mandolin"),
        # In the middle of a phrase.
        ("pinning female down", "pinning down"),
        ("pinning male down", "pinning down"),
        ("pinning_woman_down", "pinning_down"),
        ("pinning the man down, fog", "pinning down, fog"),
        ("bending girl over", "bending over"),
        ("pulling boy close", "pulling close"),
        ("(pinning female down:1.2)", "(pinning down:1.2)"),
        ("holding girl in red dress", "holding girl in red dress"),
    ],
)
def test_the_partner_is_removed_from_an_action(raw, expected):
    assert strip_partner(raw) == expected


def test_three_people_get_columns_even_if_stacked():
    cast = [*PAIR, CastEntry("man C", 3, "red beard")]
    prompt = split("riding", "lying", "standing", cast=cast)
    assert boxes(prompt) == COLUMNS
    for zone, own in zip(prompt.zones, ("silver", "black", "red beard"), strict=True):
        others = {"silver", "black", "red beard"} - {own}
        assert own in zone.text and not any(other in zone.text for other in others)


@pytest.mark.parametrize(
    "ids",
    [["woman A"], [f"guard {n}" for n in range(7)], ["woman A", "Woman A "]],
)
def test_other_numbers_of_people_are_not_split(ids):
    reply = scene(characters=[{"id": name, "action": "standing"} for name in ids])
    assert regional(reply, resolve(reply, PAIR), rating="explicit") is None


def test_someone_with_nothing_to_say_is_not_given_a_part():
    reply = scene(characters=[{"id": "woman A"}, {"id": "stranger"}])
    assert regional(reply, resolve(reply, PAIR), rating="explicit") is None


# --- Sanitizing --------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("holding female A, fog", "holding female, fog"),
        ("kissing Female B", "kissing Female"),
        ("female A/B, fog", "fog"),
        ("looking at male A/B", "looking at male"),
        ("hugging person A/person B", "hugging person"),
        ("controlsfemale B", "controls female"),
        ("person_A, fog, man B2.", "fog"),
        ("woman A's lantern", "woman's lantern"),
        # Not labels.
        ("human A-frame house", "human A-frame house"),
        ("man V-neck shirt", "man V-neck shirt"),
        ("female focus, 1boy", "female focus, 1boy"),
    ],
)
def test_labels_are_removed(raw, expected):
    assert strip_labels(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("breaks rhythm, fog", "fog"),
        ("straddling him while matching his rhythm", "straddling him"),
        ("matches rhythm", ""),
        ("matching her rhythm, sitting", "sitting"),
        ("loses control, losing control of herself, fog", "fog"),
        ("Reacts to the blow, fog", "fog"),
        ("gasping and reacting", "gasping"),
        ("lying, driving from beneath", "lying"),
        ("(reacting:1.2), fog", "fog"),
        ("(fog, reacting:1.2)", "(fog:1.2)"),
        # Literal, or only part of another word.
        ("riding a horse, driving a cart", "riding a horse, driving a cart"),
        ("chain reaction, (fog, mist:1.2)", "chain reaction, (fog, mist:1.2)"),
    ],
)
def test_abstract_phrases_are_removed(raw, expected):
    assert sanitize(raw) == expected


def test_structured_replies_are_sanitized_but_trigger_words_are_not():
    lora = Lora("a.safetensors", "reacting", 0.8)
    cast = [CastEntry("woman A", 1, "silver hair", lora)]
    people = [{"id": "woman A", "action": "reacts, hugging female A/B"}]
    reply = scene(characters=people, scene={"place": "quay", "mood": "losing control"})
    line = flatten(reply, resolve(reply, cast), rating="general", loaded={lora.name})
    assert line == "1girl, 1boy, rating:general, reacting, silver hair, hugging female, quay"


# --- Grids for four to six ---------------------------------------------------

CROWD = [*PAIR, *(CastEntry(f"woman {letter}", None, f"look {letter}") for letter in "CDEF")]


@pytest.mark.parametrize(("count", "grid"), [(4, ROW_FOUR), (5, ROW_FIVE), (6, GRID_SIX)])
def test_four_to_six_people_get_a_grid_and_are_painted_again(count, grid):
    prompt = split(*["standing"] * count, cast=CROWD[:count])
    assert prompt.two_step and boxes(prompt) == grid
    first, second, third = prompt.zones[:3]
    # The first step has no LoRAs, so their words would mean nothing.
    assert first.text == "1girl, silver hair, blue eyes, clothes 0, standing"
    assert first.detail == (
        "1girl, solo, rating:sensitive, elara_char, silver hair, blue eyes, clothes 0, standing, "
        "stone quay, moonlight"
    )
    assert (first.lora, second.lora, third.lora) == (LORA, KAELEN, None)
    assert second.detail.startswith("1boy, solo, rating:sensitive, kaelen_char")
    assert not any("silver" in zone.detail for zone in prompt.zones[1:])


@pytest.mark.parametrize("row", [COLUMNS, ROW_FOUR, ROW_FIVE])
def test_a_row_covers_the_picture_and_neighbors_barely_overlap(row):
    assert (row[0][0], row[-1][2]) == (0, 1)
    assert all((box[1], box[3]) == (0, 1) for box in row)
    assert all(0 < left[2] - right[0] < 0.03 for left, right in zip(row, row[1:]))


def test_the_grid_of_six_covers_the_picture():
    points = [(x / 20, y / 20) for x in range(21) for y in range(21)]
    for x, y in points:
        assert any(a <= x <= c and b <= y <= d for a, b, c, d in GRID_SIX)


def test_two_or_three_are_not_painted_again():
    prompt = split("standing", "sitting")
    assert not prompt.two_step
    assert all(zone.detail == "" and zone.lora is None for zone in prompt.zones)


@pytest.mark.parametrize("rating", ["questionable", "explicit"])
@pytest.mark.parametrize(
    "actions",
    [
        ("kissing", "standing"),
        ("pinning female down", "lying"),
        ("riding male", "sitting"),
        ("leaning against male", "standing"),
        ("arching back, meeting his thrusts", "thrusting up"),
        ("cowgirl position", "holding hips"),
    ],
)
def test_two_who_touch_in_an_intimate_picture_are_not_split(actions, rating):
    assert split(*actions, rating=rating) is None


@pytest.mark.parametrize(
    "actions",
    [("standing", "sitting"), ("riding a horse", "looking at female"), ("hugging own knees", "waving")],
)
def test_two_apart_in_an_explicit_picture_are_still_split(actions):
    assert split(*actions, rating="explicit") is not None


def test_an_intimate_picture_is_still_split_if_the_campaign_does_not_allow_it():
    people = [{"id": entry.label, "action": "straddling"} for entry in PAIR]
    reply = scene(characters=people)
    assert regional(reply, resolve(reply, PAIR), rating="general") is not None


def test_three_who_touch_keep_their_columns():
    cast = [*PAIR, CastEntry("man C", 3, "red beard")]
    prompt = split("kissing", "hugging", "standing", cast=cast, rating="explicit")
    assert boxes(prompt) == COLUMNS


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("none", ""),
        ("None.", ""),
        ("N/A, fog", "fog"),
        ("fog, none, quay", "fog, quay"),
        ("(none:1.2), fog", "fog"),
        ("(fog, n/a:1.2)", "(fog:1.2)"),
        ("none of them armed, nonetheless", "none of them armed, nonetheless"),
    ],
)
def test_tags_that_say_nothing_are_removed(raw, expected):
    assert sanitize(raw) == expected


def test_empty_fields_said_as_none_are_left_out():
    setting = {"place": "quay", "lighting": "N/A", "mood": "None", "background": "none"}
    people = [{"id": "woman A", "clothing": "none", "action": "standing"}]
    reply = scene(count="none", characters=people, scene=setting)
    line = flatten(reply, resolve(reply, PAIR), rating="general")
    assert line == "rating:general, silver hair, blue eyes, standing, quay"


# --- People left out, contact, crowds and ratings ----------------------------


@pytest.mark.parametrize("action", ["riding male", "straddling", "cowgirl position"])
def test_what_can_be_done_alone_is_still_split_when_not_intimate(action):
    assert split(action, "sitting") is not None

THREE = [*PAIR, CastEntry("man C", 3, "red beard")]


@pytest.mark.parametrize(
    ("shown", "absent", "missing"),
    [
        (["woman A"], [], ["man B", "man C"]),
        (["Woman A", "man B"], ["Man C"], []),
        (["woman A", "man B"], "man C", []),
        (["woman A"], [None, 3], ["man B", "man C"]),
    ],
)
def test_who_a_reply_leaves_out(shown, absent, missing):
    reply = scene(characters=[{"id": name} for name in shown], absent=absent)
    assert left_out(reply, THREE) == missing


def test_one_of_two_can_be_left_out():
    assert left_out(scene(characters=[{"id": "woman A"}]), PAIR) == ["man B"]
    assert left_out(scene(characters=[{"id": "woman A"}], absent="man B"), PAIR) == []
    assert left_out(scene(characters=[]), PAIR[:1]) == []


def test_the_one_in_the_loft_keeps_both_in_one_prompt():
    assert split("lying on bed, receiving female B", "sitting", rating="explicit") is None
    assert strip_partner("receiving female") == "receiving"


def test_those_only_talked_of_are_removed_and_the_rest_counted():
    cast = [
        CastEntry("man A", 1, "tall"),
        CastEntry("man B", 2, "elf"),
        CastEntry("person D", None, "", talked_of=True),
    ]
    people = [{"id": entry.label, "action": "drinking"} for entry in cast]
    reply = without_talked_of(scene(count="1boy, 3others", characters=people), cast)
    assert [item.id for item in reply.characters] == ["man A", "man B"]
    assert reply.count == "2boys"
    assert left_out(reply, cast) == []


@pytest.mark.parametrize(
    ("bath", "told", "action", "clothing", "expected"),
    [
        (True, "", "standing", "linen shirt, leather coat, bastard sword", "linen shirt"),
        (True, "", "standing", "heavy leather armor, holding battleaxe", "clothed"),
        (True, "Vakten har rustningen p\u00e5.", "standing", "leather armor", "leather armor"),
        (True, "He keeps his sword.", "standing", "leather coat, sword", "sword"),
        (False, "", "lying on the bed", "nude, dark cloak", "nude"),
        (False, "", "sitting", "leather armor", "leather armor"),
        (True, "", "standing", "petticoat, corset", "petticoat, corset"),
    ],
)
def test_gear_is_left_out_of_baths_and_beds(bath, told, action, clothing, expected):
    cast = [CastEntry("man A", 1, "tall", bath=bath, gear=gear_in(told))]
    people = [{"id": "man A", "clothing": clothing, "action": action}]
    assert without_gear(scene(characters=people), cast).characters[0].clothing == expected


@pytest.mark.parametrize(
    "action",
    [
        "lying on top of him",
        "lying on top of male",
        "lying on top, hands on chest",
        "driving her movements",
        "guiding his hips",
        "pinning female down",
    ],
)
def test_new_kinds_of_contact_are_found(action):
    assert split(action, "standing", rating="explicit") is None


@pytest.mark.parametrize(
    "action", ["lying on top of blanket", "lying on top of her bed", "guiding her horse"]
)
def test_words_that_only_look_like_contact(action):
    assert split(action, "standing", rating="explicit") is not None


@pytest.mark.parametrize("action", ["kissing", "embracing", "hugging female"])
def test_two_who_clearly_hold_each_other_share_one_prompt_at_any_rating(action):
    assert split(action, "standing") is None


@pytest.mark.parametrize("crop", ["close-up", "upper body", "face_focus"])
def test_two_in_a_tight_crop_share_one_prompt(crop):
    assert split("standing", "drinking", scene={"place": f"tavern, {crop}"}) is None


@pytest.mark.parametrize(
    ("look", "expected"), [("man", "2boys, dwarf"), ("stout", "1boy, 1other, dwarf")]
)
def test_a_count_by_kind_is_made_plain(look, expected):
    cast = [CastEntry("man A", 1, "tall"), CastEntry("person B", 2, look)]
    people = [{"id": entry.label, "action": "drinking"} for entry in cast]
    reply = scene(count="1boy, 1dwarf", characters=people)
    line = flatten(reply, resolve(reply, cast), rating="general")
    assert line.startswith(f"{expected}, rating:general")
    prompt = regional(reply, resolve(reply, cast), rating="general")
    assert prompt.zones[1].text.startswith("1boy" if look == "man" else "1other")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("azurbl\u00e5 r\u00e5kristall pulserar, fog", "azure raw crystal pulsing, fog"),
        ("glow och mist, fog", "fog"),
        ("doppelg\u00e4nger, fog", "doppelg\u00e4nger, fog"),
    ],
)
def test_swedish_tags_are_removed(raw, expected):
    assert sanitize(raw) == expected


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ("empty tavern, diverse crowd, patrons, candle", "empty tavern, candle"),
        ("obsidian dome, varied patrons, hooded crowd", "obsidian dome, hooded crowd"),
        ("secret chamber, varied hair colors, altar", "secret chamber, altar"),
        ("busy tavern, diverse crowd", "busy tavern, diverse crowd"),
    ],
)
def test_crowds_fit_the_place(tags, expected):
    assert [tag.strip() for tag in without_crowd(tags).split(",")] == expected.split(", ")


@pytest.mark.parametrize(
    ("rating", "clothing", "action", "expected"),
    [
        ("questionable", "clothed, corset", "drinking", "sensitive"),
        ("questionable", "partially clothed", "drinking", "questionable"),
        ("questionable", "clothed", "straddling him", "questionable"),
        ("questionable", "clothed", "lying on top of him", "questionable"),
        ("questionable", "", "drinking", "questionable"),
        ("explicit", "clothed", "drinking", "sensitive"),
        ("explicit", "clothed, linen shirt", "sitting under exposed beams", "sensitive"),
        ("explicit", "clothed", "blowjob", "explicit"),
        ("explicit", "clothed", "exposed breasts", "explicit"),
        ("explicit", "clothed", "masturbating", "explicit"),
        ("explicit", "nude", "sitting", "explicit"),
        ("explicit", "", "drinking", "explicit"),
        ("general", "clothed", "drinking", "general"),
    ],
)
def test_only_a_clothed_questionable_picture_is_toned_down(rating, clothing, action, expected):
    people = [{"id": "woman A", "clothing": clothing, "action": action}]
    assert tone_down(scene(rating=rating, characters=people)).rating == expected


# --- Scenes from play ----------------------------------------------------------


def bath(count="5people"):
    looks = ["male elf", "male dwarf", "female human", "female tiefling", "male human"]
    cast = [CastEntry(f"person {n}", n, look) for n, look in enumerate(looks)]
    people = [{"id": entry.label, "clothing": "clothed", "action": "standing"} for entry in cast]
    setting = {"place": "marmor pool room", "background": "empty room, diverse crowd, no people"}
    reply = scene(count=count, rating="general", characters=people, scene=setting)
    return reply, resolve(reply, cast)


def test_five_in_a_bath_are_counted_and_the_room_is_not_called_empty():
    reply, characters = bath()
    line = flatten(reply, characters, rating="explicit")
    prompt = regional(reply, characters, rating="explicit")
    for text in (line, prompt.base):
        assert text.startswith("3boys, 2girls, rating:general")
        assert "marble pool room" in text and ", room" in text
        assert not any(word in text for word in ("empty", "people", "crowd", "marmor"))
    assert "wide shot" in prompt.base
    assert [zone.text.split(", ")[0] for zone in prompt.zones] == [
        "1boy",
        "1boy",
        "1girl",
        "1girl",
        "1boy",
    ]
    assert all("marble pool room" in zone.detail for zone in prompt.zones)


def test_a_tight_crop_of_three_is_not_a_wide_shot():
    cast = [*PAIR, CastEntry("man C", 3, "red beard")]
    wide = split("standing", "sitting", "drinking", cast=cast)
    tight = split("upper_body", "sitting", "drinking", cast=cast)
    assert "wide shot" in wide.base and "wide shot" not in tight.base


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("marmor pool room", "marble pool room"),
        ("marmorkant, marmorbord, marmortrappan", "marble edge, marble table, marble stairs"),
        ("marmorpelare, fog", "fog"),
        ("marmoreal statue, marmoset", "marmoreal statue, marmoset"),
    ],
)
def test_marble_in_swedish_never_reaches_the_image_model(raw, expected):
    assert sanitize(raw) == expected
