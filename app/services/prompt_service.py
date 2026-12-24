"""Build the prompts for the LLMs. No database or network access here."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from app.schemas.character import Character
from app.schemas.game import MessageOut, TurnOut
from app.schemas.state import CampaignState
from app.services import character_service
from app.services.names import name_key
from app.services.state_service import AMBIENCE_TRACKS

# Limits in characters, so long campaigns still fit the model's context.
MAX_HISTORY = 24_000
MAX_LIST = 4_000
MAX_PARTY = 12_000
# Features and spells listed per character.
MAX_SHEET_ENTRIES = 80
# For the prompt translator, which may be a small local model.
MAX_SCENE = 6_000
MAX_EARLIER = 2_000
MAX_APPEARANCES = 6_000
# Shorter parts of a name, such as "the" and "of", are too common to look for.
MIN_NAME_PART = 4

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

# Added only when there are character sheets.
PARTY_RULES = """
Party:
- The party list holds the character sheets, with every modifier already calculated. The
  role pc is the player's own character. You voice companions and npcs.
- The app calculates checks made by characters in that list. Give their dice_check a check
  instead of a text:
  {"type": "dice_check", "check": {"character": "Name", "type": "skill", "skill": "Stealth",
   "ability": null, "dc": 15, "mode": "normal", "success": true}}
- type is skill, ability, save, attack or spell_attack. Use the English skill names from
  the sheet. ability and save need an ability such as DEX, and attack uses the ability of
  the weapon. For attacks, dc is the target's armor class.
- mode is normal, advantage or disadvantage. The last two use the next two rolls.
- Work out the result from the roll and the sheet before you narrate it, and put what you
  narrated in success.
- Checks by anyone else have a text and no check, and use one roll.

state_changes can also hold these, only for characters in the party list:
  "hp_changes": [{"character": "Name", "type": "damage", "amount": "2d6+3"}],
  "spell_slots_used": [{"character": "Name", "level": 1}],
  "xp_award": 0
- The type of an hp_change is damage, healing or temp_hp. The amount is dice or a number.
  The app rolls and shows it, so describe the wound but never the number.
- Report each spell slot used, with the level of the slot. Characters cannot cast with
  slots they do not have.
- xp_award is the XP for each party member, only for overcoming a real challenge.
- Never level a character up. The player does that in the app.

Characters at 0 hp:
- Their condition is dying, stable, dead or down. All of them are unconscious or worse and
  cannot act, whatever the player writes.
- The app makes the death saves of the dying and lists the results. Narrate those results.
  Never roll, repeat or decide a death save, and never decide that a character dies.
- Damage to someone at 0 hp is an hp_change as usual. Add "critical": true to it if the hit
  was critical, as any hit from within 5 feet is.
- If someone stops a character from dying without healing, such as with a Medicine check
  or Spare the Dying, add "stabilized": ["Name"] to state_changes.
- Healing wakes the dying and the stable. The dead stay dead: only the player can bring
  them back, in the app."""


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


def _sheet(character: Character) -> str:
    """One character as compact JSON."""
    sheet = character_service.to_out(character)
    bonus, modifiers = sheet.proficiency_bonus, sheet.ability_modifiers
    values = {
        "name": sheet.name,
        "role": sheet.role,
        "class": sheet.class_name,
        "subclass": sheet.subclass,
        "level": sheet.level,
        "hp": f"{sheet.hp_current}/{sheet.hp_max}",
        "condition": None if sheet.condition == "up" else sheet.condition,
        "temp_hp": sheet.temp_hp,
        "ac": sheet.ac,
        "abilities": modifiers,
        "saves": sheet.saves,
        "skills": sheet.skills,
        "attack": {ability: modifiers[ability] + bonus for ability in ("STR", "DEX")},
        "spell_attack": sheet.spell_attack,
        "spell_save_dc": sheet.spell_save_dc,
        "spell_slots": {
            level: f"{slot.current}/{slot.max}" for level, slot in sheet.spell_slots.items()
        },
        "spells": [spell.name for spell in sheet.spells[:MAX_SHEET_ENTRIES]],
        "features": sheet.unlocked_features[:MAX_SHEET_ENTRIES],
        "attitude": sheet.trust_note,
    }
    known = {key: value for key, value in values.items() if value not in (None, "", [], {})}
    return json.dumps(known, ensure_ascii=False, separators=(",", ":"))


def _party(characters: list[Character]) -> str:
    """The sheets that fit, the player's own first."""
    order = ("pc", "companion", "npc")
    lines, remaining = [], MAX_PARTY
    for character in sorted(characters, key=lambda item: order.index(item.role)):
        line = _sheet(character)
        remaining -= len(line)
        if lines and remaining < 0:
            break
        lines.append(line)
    return "\n".join(["Party (hp and spell slots are remaining/maximum):", *lines])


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
    death_saves: Sequence[str] = (),
) -> list[dict[str, str]]:
    system = "\n".join(
        [
            RULES,
            *([PARTY_RULES] if state.characters else []),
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
            *([_party(state.characters)] if state.characters else []),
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
            *(
                ["\n".join(["DEATH SAVES MADE THIS TURN, ALREADY IN THE SHEETS", *death_saves])]
                if death_saves
                else []
            ),
            f"D20 ROLLS FOR THIS TURN\n{', '.join(map(str, dice_pool))}",
            f"THE PLAYER'S TURN\n{player_text}",
            "Reply with the JSON object only.",
        ]
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


# --- Scene images ------------------------------------------------------------


def _scene(turns: list[TurnOut]) -> list[str]:
    """The story without dice checks, which cannot be seen."""
    lines: list[str] = []
    for turn in turns:
        lines.append(f"Player: {turn.player_text}")
        lines.extend(_message_line(item) for item in turn.messages if item.type != "dice_check")
    return lines


def _is_mentioned(name: str, text: str) -> bool:
    """Whether a name, or a longer part of it, is in text folded by name_key()."""
    key = name_key(name)
    names = [key, *(part for part in key.split() if len(part) >= MIN_NAME_PART)]
    pattern = "|".join(map(re.escape, names))
    # "Mira's" and the Swedish "Miras" are also Mira.
    return re.search(rf"(?<!\w)(?:{pattern})(?:['’]?s)?(?!\w)", text) is not None


def build_image_prompt(
    instructions: str, story: list[TurnOut], characters: list[Character]
) -> list[dict[str, str]]:
    """Ask the prompt translator to describe the last turn of the story as a picture."""
    scene = _newest(_scene(story[-1:]), MAX_SCENE)
    earlier = _newest(_scene(story[:-1]), MAX_EARLIER)
    text = name_key("\n".join(scene))
    # The player writes as "I", so their own character is present without being named.
    present = [
        item
        for item in characters
        if item.visual_prompt and (item.role == "pc" or _is_mentioned(item.name, text))
    ]
    # Last, as _section() keeps the end of a list that is too long.
    present.sort(key=lambda item: item.role == "pc")
    appearances = [
        f"{item.name}{' (the player)' if item.role == 'pc' else ''}: {item.visual_prompt}"
        for item in present
    ]
    parts = []
    if earlier:
        parts.append("\n".join(["WHAT HAPPENED BEFORE, ONLY FOR CONTEXT", *earlier]))
    parts.append("\n".join(["THE SCENE TO DRAW", *scene]))
    if appearances:
        title = "APPEARANCE OF CHARACTERS, IF THEY ARE SEEN"
        parts.append(_section(title, appearances, MAX_APPEARANCES))
    parts.append("Reply with the image prompt only.")
    return [
        {"role": "system", "content": instructions},
        {"role": "user", "content": "\n\n".join(parts)},
    ]
