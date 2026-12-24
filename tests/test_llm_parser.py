from __future__ import annotations

import json

import pytest

from app.errors import LlmError
from app.services.llm_parser import parse_reply

REPLY = {
    "messages": [
        {"speaker": "DM", "type": "narration", "action": None, "text": "Fog, [thick,] rolls in."},
        {"speaker": "Mira", "type": "character", "action": "nods", "text": "Välkommen!"},
        {"speaker": "DM", "type": "dice_check", "text": "Perception 14 vs DC 12"},
    ],
    "state_changes": {"currency_delta": {"pp": None, "gp": -2}, "add_items": ["Rope"]},
}
VALID = json.dumps(REPLY)


def assert_complete(reply, status="ok"):
    assert reply.status == status
    assert [m.type for m in reply.messages] == ["narration", "character", "dice_check"]
    assert reply.messages[0].text == "Fog, [thick,] rolls in."
    assert (reply.messages[1].speaker, reply.messages[1].action) == ("Mira", "nods")
    assert reply.changes.currency_delta.total_cp == -200
    assert reply.changes.add_items[0].name == "Rope"


@pytest.mark.parametrize(
    "raw",
    [
        VALID,
        f"```json\n{VALID}\n```",
        f"```\n{VALID}\n```",
        f'Sure! Here is {{your}} "turn:\n\n{VALID}\n\nEnjoy {{it}}!',
        f'<think>Maybe {{"messages": [{{"text": "draft"}}]}}</think>\n{VALID}',
        json.dumps({"response": REPLY}),
    ],
)
def test_wrapped_json_is_found(raw):
    assert_complete(parse_reply(raw))


def test_trailing_commas_are_repaired_outside_strings_only():
    raw = VALID.replace("}]", "},\n ]").replace('["Rope"]', '["Rope",]')[:-1] + ",}"
    assert_complete(parse_reply(f"```json\n{raw}\n```"), status="repaired")


def test_line_breaks_inside_strings_are_accepted():
    reply = parse_reply('{"messages": [{"speaker": "DM", "text": "One\n\nTwo"}]}')
    assert (reply.status, reply.messages[0].text) == ("ok", "One\n\nTwo")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ({}, ("DM", "narration")),
        ({"speaker": "Mira"}, ("Mira", "character")),
        ({"speaker": "Mira", "type": "shout"}, ("Mira", "character")),
        ({"speaker": "Mira", "type": ["x"]}, ("Mira", "character")),
        ({"speaker": "dm", "type": "character"}, ("DM", "narration")),
        ({"speaker": "Narrator", "type": "Narration"}, ("DM", "narration")),
        ({"speaker": "Mira", "type": "dice_check"}, ("Mira", "dice_check")),
    ],
)
def test_type_and_speaker_are_made_consistent(message, expected):
    (parsed,) = parse_reply(json.dumps({"messages": [{"text": "Hi", **message}]})).messages
    assert (parsed.speaker, parsed.type) == expected


def test_empty_messages_are_left_out():
    messages = [{"text": " "}, {"speaker": "Bo", "action": "waves", "text": None}, {"text": "Hi"}]
    parsed = parse_reply(json.dumps({"messages": messages})).messages
    assert [(m.action, m.text) for m in parsed] == [("waves", ""), (None, "Hi")]


@pytest.mark.parametrize(
    "changes",
    [
        "none",
        [],
        {"currency_delta": {"gp": -5}, "add_items": [{"name": "Rope", "quantity": -1}]},
        {"currency_delta": {"gp": "lots"}},
        {"add_items": "Rope"},
    ],
)
def test_bad_state_changes_keep_the_messages_but_apply_nothing(changes):
    reply = parse_reply(json.dumps(REPLY | {"state_changes": changes}))
    assert reply.status == "state_rejected"
    assert len(reply.messages) == 3
    assert reply.changes.currency_delta.total_cp == 0
    assert reply.changes.add_items == []


@pytest.mark.parametrize("reply", [{"state_changes": None}, {}])
def test_missing_state_changes_mean_no_change(reply):
    parsed = parse_reply(json.dumps({"messages": [{"text": "Hi"}], **reply}))
    assert (parsed.status, parsed.changes.add_items) == ("ok", [])


@pytest.mark.parametrize(
    "raw",
    [
        "The fog rolls in.",
        VALID[:-30],
        '{"messages": []}',
        '{"messages": "Hi"}',
        '{"messages": [{"text": "Hi"}, 5]}',
        '{"messages": [{"text": "\\ud800"}]}',
        '{"text": "Hi"}',
        "[1, 2]",
        "{" * 5000,
        '{"a":' * 5000,
        '{"messages": ' + "[" * 200_000,
        '{"messages": ' + "9" * 10_000 + "}",
    ],
)
def test_unusable_replies_become_one_narration(raw):
    reply = parse_reply(raw)
    assert reply.status == "raw_text"
    (message,) = reply.messages
    assert (message.speaker, message.type, message.text) == ("DM", "narration", raw)
    assert reply.changes.currency_delta.total_cp == 0


def test_fences_are_not_shown_in_the_fallback():
    assert parse_reply("```text\nThe fog rolls in.\n```").messages[0].text == "The fog rolls in."


@pytest.mark.parametrize("raw", ["", "  \n", "<think>Hmm</think>"])
def test_empty_replies_are_errors(raw):
    with pytest.raises(LlmError, match="empty"):
        parse_reply(raw)
