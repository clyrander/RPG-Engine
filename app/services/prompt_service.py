"""Build the prompt for the Dungeon Master. No database or network access here."""

from __future__ import annotations

from typing import Any

from app.schemas.game import MessageOut, TurnOut
from app.schemas.state import CampaignState
from app.services.state_service import AMBIENCE_TRACKS

# Limits in characters, so long campaigns still fit the model's context.
MAX_HISTORY = 24_000
MAX_LIST = 4_000

RULES = """\
You are the Dungeon Master of a tabletop role-playing game. Narrate the world and voice
every character except the player's own. Never decide what the player's character says,
thinks or does. Write in the language the player uses.

Reply with a single JSON object and nothing else, in this form:
{
  "messages": [
    {"speaker": "DM", "type": "narration", "text": "What happens"},
    {"speaker": "Character name", "type": "character", "action": "short action or null", "text": "What they say"},
    {"speaker": "DM", "type": "dice_check", "text": "Perception: 14 + 3 = 17 vs DC 15, success"}
  ],
  "state_changes": {
    "currency_delta": {"pp": 0, "gp": 0, "sp": 0, "cp": 0},
    "add_items": [{"name": "Item", "quantity": 1, "note": null}],
    "remove_items": [{"name": "Item", "quantity": 1}],
    "journal_entry": null,
    "npc_updates": [{"name": "NPC name", "disposition_delta": 0, "note": null}],
    "in_combat": null,
    "ambience": null
  }
}

Messages:
- Give each speaker their own message, in the order things happen.

Dice:
- You cannot roll dice. Each turn lists d20 rolls made for you. Use them in the given
  order, one per d20 needed, and never change, skip or invent a roll.
- Set the DC from the situation, not from the roll. Report each check as a dice_check.

State changes:
- The app keeps the records. Report only what changed this turn, never totals.
- Use null, 0 or an empty list for what did not change.
- The party cannot spend coins or use items it does not have. Let the attempt fail.
- Reuse the exact names of listed items and characters.
- journal_entry is one short note, only for events worth remembering.
- disposition runs from -100 (hostile) to 100 (allied). Most deltas are within 10.
- in_combat is true when a fight starts and false when it ends.
- ambience is one of: """ + ", ".join(sorted(AMBIENCE_TRACKS)) + "."


def _newest(entries: list[str], limit: int) -> list[str]:
    """The latest entries that fit, in their original order."""
    kept: list[str] = []
    remaining = limit
    for entry in reversed(entries):
        remaining -= len(entry) + 1
        if remaining < 0:
            break
        kept.append(entry)
    # One oversized entry is cut rather than leaving no context at all.
    return kept[::-1] or [entry[-limit:] for entry in entries[-1:]]


def _coins(total_cp: int) -> str:
    gp, rest = divmod(total_cp, 100)
    return f"{gp} gp, {rest // 10} sp, {rest % 10} cp"


def _section(title: str, entries: list[str], limit: int = MAX_LIST) -> str:
    lines = _newest([f"- {entry}" for entry in entries], limit)
    return "\n".join([f"{title}:", *(lines or ["- none"])])


def _with_note(text: str, note: str) -> str:
    return f"{text} ({note})" if note else text


def _message_line(message: MessageOut) -> str:
    if message.type == "dice_check":
        return f"[Dice check] {message.text}"
    action = f" ({message.action})" if message.action else ""
    return f"{message.speaker}{action}: {message.text}"


def _transcript(history: list[TurnOut]) -> str:
    lines: list[str] = []
    for turn in history:
        lines.append(f"Player: {turn.player_text}")
        lines.extend(_message_line(message) for message in turn.messages)
    return "\n".join(_newest(lines, MAX_HISTORY)) or "The campaign starts now."


def build_prompt(
    campaign: dict[str, Any],
    state: CampaignState,
    history: list[TurnOut],
    *,
    player_text: str,
    dice_pool: list[int],
) -> list[dict[str, str]]:
    system = "\n".join(
        [
            RULES,
            "",
            f"Campaign: {campaign['display_name']}",
            f"Rules system: {campaign['system_tag']}",
            f"Premise: {campaign['description'] or 'none given'}",
        ]
    )
    # The story is a transcript instead of chat turns: earlier replies without their
    # state changes would teach the model to leave them out.
    user = "\n\n".join(
        [
            f"STORY SO FAR\n{_transcript(history)}",
            "CURRENT STATE",
            f"Coins: {_coins(state.total_cp)}\n"
            f"In combat: {'yes' if state.in_combat else 'no'}\n"
            f"Ambience: {state.ambience or 'none'}",
            _section(
                "Inventory",
                [_with_note(f"{item.quantity} x {item.name}", item.note) for item in state.items],
            ),
            _section(
                "Known characters",
                [_with_note(f"{npc.name}: {npc.disposition}", npc.note) for npc in state.npcs],
            ),
            # Entries without a turn are the player's private notes.
            _section(
                "Journal", [entry.text for entry in state.journal if entry.turn_id is not None]
            ),
            f"D20 ROLLS FOR THIS TURN\n{', '.join(map(str, dice_pool))}",
            f"THE PLAYER'S TURN\n{player_text}",
            "Reply with the JSON object only.",
        ]
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
