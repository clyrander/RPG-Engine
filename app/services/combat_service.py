"""The fight going on: who is in it, whose turn it is, and the enemies' hit points.

The Dungeon Master names enemies and what hits them. Python rolls initiative and damage,
and alone decides who is bloodied, who is defeated and whose turn comes next.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.errors import Conflict, NotFound
from app.schemas.character import Character
from app.schemas.combat import (
    MAX_ENEMIES,
    Combat,
    Combatant,
    CombatantOut,
    CombatOut,
    Monster,
    NewEnemy,
)
from app.schemas.dice import Rolled
from app.schemas.state import HpChange, StateChanges
from app.services import character_service, party_service
from app.services import rules_engine as rules
from app.services.names import name_key

TOO_MANY = f"A fight has at most {MAX_ENEMIES} enemies, so some were left out"

logger = logging.getLogger(__name__)


def read(conn: sqlite3.Connection) -> Combat:
    row = conn.execute("SELECT data FROM combat WHERE id = 1").fetchone()
    return Combat.model_validate_json(row["data"]) if row else Combat()


def write(conn: sqlite3.Connection, fight: Combat) -> None:
    conn.execute(
        """
        INSERT INTO combat (id, data) VALUES (1, ?)
        ON CONFLICT (id) DO UPDATE SET data = excluded.data
        """,
        (fight.model_dump_json(),),
    )


def check_all(conn: sqlite3.Connection) -> None:
    """Raise ValueError if an imported database holds an invalid fight."""
    read(conn)


def _is_fighting(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT in_combat FROM campaign_state WHERE id = 1").fetchone()
    return bool(row and row["in_combat"])


# --- Turn order --------------------------------------------------------------


@dataclass(frozen=True)
class Fighter:
    """A combatant together with what the sheet says, if there is one."""

    entry: Combatant
    name: str
    role: str
    status: str

    @property
    def is_enemy(self) -> bool:
        return self.role in ("enemy", "npc")

    @property
    def can_act(self) -> bool:
        return self.status in ("up", "bloodied")


def _turn_key(entry: Combatant) -> tuple[int, int]:
    # The party joins first, so it wins ties.
    return -entry.initiative, entry.id


def _status(entry: Combatant, sheet: Character | None) -> str:
    if entry.left:
        return "left"
    source = entry.monster or sheet
    if source.hp_current == 0:
        return "defeated" if entry.monster else character_service.condition(sheet)
    return "bloodied" if rules.is_bloodied(source.hp_current, source.hp_max) else "up"


def turn_order(fight: Combat, characters: Iterable[Character]) -> list[Fighter]:
    """Everyone in the fight. Characters without a sheet any more are left out."""
    sheets = {item.id: item for item in characters}
    line = []
    for entry in sorted(fight.combatants, key=_turn_key):
        sheet = sheets.get(entry.character_id)
        if entry.monster is None and sheet is None:
            continue
        name = entry.monster.name if entry.monster else sheet.name
        role = "enemy" if entry.monster else sheet.role
        line.append(Fighter(entry, name, role, _status(entry, sheet)))
    return line


def _first_able(line: Sequence[Fighter], start: int, number: int) -> tuple[int, int] | None:
    """The place and round of the first who can act, from a place in the order."""
    for index in range(start, start + len(line)):
        if line[index % len(line)].can_act:
            return index % len(line), number + index // len(line)
    return None


def current(fight: Combat, line: Sequence[Fighter]) -> tuple[int, int] | None:
    """The place in the order of whoever's turn it is, and the round. None if nobody can act.

    The stored one may have fallen since, and then the next one is up.
    """
    active = next((item for item in fight.combatants if item.id == fight.active_id), None)
    start = 0
    if active is not None:
        places = (i for i, item in enumerate(line) if _turn_key(item.entry) >= _turn_key(active))
        start = next(places, len(line))
    return _first_able(line, start, fight.round)


@dataclass(frozen=True)
class Exchange:
    """The turns that one reply covers, and where the fight stands after it."""

    names: tuple[str, ...]
    next_name: str
    next_id: int
    next_round: int
    # Where the fight stood when the Dungeon Master was asked.
    seen: tuple[int | None, int]


def plan_exchange(fight: Combat, characters: Iterable[Character]) -> Exchange | None:
    """From whoever is up, through the next player character, to the one after that.

    If no player character can act, it is one round.
    """
    line = turn_order(fight, characters)
    now = current(fight, line)
    if now is None:
        return None
    start, number = now
    has_pc = any(item.role == "pc" and item.can_act for item in line)
    names: list[str] = []
    pc_acted = False
    index = start
    while True:
        fighter = line[index % len(line)]
        if fighter.can_act:
            is_pc = fighter.role == "pc"
            if (is_pc and pc_acted) or (not has_pc and index == start + len(line)):
                break
            pc_acted = pc_acted or is_pc
            names.append(fighter.name)
        index += 1
    return Exchange(
        names=tuple(names),
        next_name=fighter.name,
        next_id=fighter.entry.id,
        next_round=number + index // len(line),
        seen=(fight.active_id, fight.round),
    )


def advance(conn: sqlite3.Connection, exchange: Exchange) -> None:
    """Move on after a reply. Call before its changes are applied.

    If the player moved the turn or ended the fight meanwhile, that stands.
    """
    fight = read(conn)
    if not _is_fighting(conn) or (fight.active_id, fight.round) != exchange.seen:
        return
    if all(item.id != exchange.next_id for item in fight.combatants):
        return
    fight.active_id, fight.round = exchange.next_id, exchange.next_round
    write(conn, fight)


# --- Showing it --------------------------------------------------------------


def to_out(fight: Combat, characters: Iterable[Character]) -> CombatOut:
    line = turn_order(fight, characters)
    now = current(fight, line)
    return CombatOut(
        round=now[1] if now else fight.round,
        combatants=[
            CombatantOut(
                id=item.entry.id,
                character_id=item.entry.character_id,
                name=item.name,
                is_enemy=item.is_enemy,
                initiative=item.entry.initiative,
                is_active=now is not None and index == now[0],
                status=item.status,
            )
            for index, item in enumerate(line)
        ],
    )


def describe(
    fight: Combat, characters: Iterable[Character], exchange: Exchange | None
) -> str:
    """The fight for the Dungeon Master, who may know the enemies' hit points."""
    line = turn_order(fight, characters)
    now = current(fight, line)
    lines = [f"Fight, round {now[1] if now else fight.round}, in turn order:"]
    for index, item in enumerate(line):
        parts = [f"- {item.entry.initiative} {item.name} ({item.role})"]
        if monster := item.entry.monster:
            parts.append(f"hp {monster.hp_current}/{monster.hp_max}")
            if monster.ac is not None:
                parts.append(f"ac {monster.ac}")
        if item.status != "up":
            parts.append("Bloodied" if item.status == "bloodied" else item.status)
        if now is not None and index == now[0]:
            parts.append("acts now")
        lines.append(", ".join(parts))
    if not any(item.is_enemy for item in line):
        # The reply forgot them, or the fight began before the app kept track of any.
        lines.append("No enemies are listed yet. Report those in the fight in enemies.")
    if exchange is not None:
        lines.append(
            f"This reply covers these turns, in this order: {', '.join(exchange.names)}. "
            f"Then stop, before the next turn of {exchange.next_name}."
        )
    return "\n".join(lines)


# --- Changes by the Dungeon Master -------------------------------------------


def _add(fight: Combat, bonus: int, **who: object) -> tuple[Combatant, int]:
    """Let someone join, and return their d20 roll as well."""
    roll = rules.roll_dice("1d20").total
    entry = Combatant(id=fight.next_id, initiative=roll + bonus, **who)
    fight.next_id += 1
    fight.combatants.append(entry)
    return entry, roll


def _add_character(fight: Combat, character: Character) -> tuple[Combatant, int]:
    bonus = rules.ability_modifier(character.abilities["DEX"])
    return _add(fight, bonus, character_id=character.id)


def _is_one_of(key: str, name: str) -> bool:
    """Whether a name is this one, or this one with a number, such as Goblin 2."""
    return re.fullmatch(rf"{re.escape(key)}(?: \d+)?", name_key(name)) is not None


def _grouped(enemies: Iterable[NewEnemy]) -> list[list[NewEnemy]]:
    """One entry for each enemy, with those of the same name together."""
    groups: dict[str, list[NewEnemy]] = {}
    for enemy in enemies:
        groups.setdefault(name_key(enemy.name), []).extend([enemy] * enemy.count)
    return list(groups.values())


def _join(
    fight: Combat, characters: Sequence[Character], enemies: Iterable[NewEnemy]
) -> list[str]:
    """Add party members who are missing and new enemies, and roll their initiative."""
    joined: list[tuple[Combatant, str, int]] = []
    notes: list[str] = []
    present = {item.character_id for item in fight.combatants}
    for character in characters:
        if character.role != "npc" and character.id not in present:
            entry, roll = _add_character(fight, character)
            joined.append((entry, character.name, roll))

    sheets = {name_key(item.name): item for item in characters}
    # Without the enemies of this reply, so that its own names cannot block each other.
    known = [item.name for item in turn_order(fight, characters)]
    taken = {name_key(name) for name in known}
    count = sum(item.monster is not None for item in fight.combatants)
    for group in _grouped(enemies):
        name = group[0].name
        key = name_key(name)
        if any(_is_one_of(key, other) for other in known):
            # Models often repeat the whole list, which must not double the enemies.
            notes.append(f"{name} is already in the fight")
            continue
        if key in sheets:
            entry, roll = _add_character(fight, sheets[key])
            joined.append((entry, sheets[key].name, roll))
            continue
        for number, enemy in enumerate(group, start=1):
            full_name = f"{name} {number}" if len(group) > 1 else name
            if name_key(full_name) in taken:
                continue
            if count >= MAX_ENEMIES:
                if TOO_MANY not in notes:
                    notes.append(TOO_MANY)
                break
            taken.add(name_key(full_name))
            count += 1
            monster = Monster(name=full_name, hp_current=enemy.hp, hp_max=enemy.hp, ac=enemy.ac)
            entry, roll = _add(fight, enemy.initiative, monster=monster)
            joined.append((entry, full_name, roll))

    if joined:
        joined.sort(key=lambda item: _turn_key(item[0]))
        order = ", ".join(f"{name} ({entry.initiative})" for entry, name, _ in joined)
        line = f"Initiative: {order}"
        if len(joined) <= party_service.MAX_ROLLS_SHOWN:
            line = Rolled(line, 20, [roll for *_, roll in joined])
        notes.insert(0, line)
    if fight.active_id is None and fight.combatants:
        fight.active_id = min(fight.combatants, key=_turn_key).id
    return notes


def _find_enemy(line: Iterable[Fighter], name: str) -> Fighter | str:
    """The enemy with this name, or a line for the player if it is unclear who is meant."""
    key = name_key(name)
    enemies = [item for item in line if item.is_enemy]
    for item in enemies:
        if name_key(item.name) == key:
            return item
    group = [item for item in enemies if _is_one_of(key, item.name)]
    # "Goblin" is clear enough once only one of them is still standing.
    standing = [item for item in group if item.can_act]
    if len(standing) == 1:
        return standing[0]
    logger.warning("unclear_target: %d enemies match a name in a fight", len(group))
    if group:
        return f"It is unclear which {name} was meant, so nothing was changed"
    return f"Nobody called {name} is in the fight, so nothing was changed"


def _change_monster(monster: Monster, change: HpChange) -> str:
    """Damage or heal a monster. The line for the player never tells its hit points."""
    if change.type == "temp_hp":
        return f"The app does not track temporary HP for {monster.name}"
    if monster.hp_current == 0:
        if change.type == "healing":
            return f"{monster.name} is defeated and cannot be healed"
        return f"{monster.name} is already defeated"
    amount, rolled, roll = party_service.roll_amount(change)
    was_bloodied = rules.is_bloodied(monster.hp_current, monster.hp_max)
    if change.type == "healing":
        monster.hp_current = min(monster.hp_current + amount, monster.hp_max)
        note = f"{monster.name} is healed{rolled}"
    else:
        monster.hp_current = max(0, monster.hp_current - amount)
        note = f"{monster.name} takes {amount} damage{rolled}"
    is_bloodied = rules.is_bloodied(monster.hp_current, monster.hp_max)
    if monster.hp_current == 0:
        note += ", defeated"
    elif is_bloodied != was_bloodied:
        note += ", Bloodied" if is_bloodied else ", no longer Bloodied"
    return party_service.with_dice(note, change, roll)


def apply_changes(
    conn: sqlite3.Connection, changes: StateChanges, *, was_fighting: bool, fighting: bool
) -> list[str]:
    """Start the fight, let others join, and change the enemies.

    Characters with a sheet are left to party_service. Call settle() after both.
    """
    if not was_fighting and not fighting:
        return []
    fight = read(conn) if was_fighting else Combat()
    characters = character_service.read_all(conn)
    notes = _join(fight, characters, changes.enemies) if fighting else []
    sheets = {name_key(item.name) for item in characters}
    for change in changes.hp_changes:
        if name_key(change.character) in sheets:
            continue
        found = _find_enemy(turn_order(fight, characters), change.character)
        if isinstance(found, str):
            notes.append(found)
        elif found.entry.monster is None:
            # An npc whose sheet has a numbered name, such as Guard 1.
            notes.append(f"{found.name} was not named in full, so nothing was changed")
        else:
            notes.append(_change_monster(found.entry.monster, change))
    for name in changes.enemies_left:
        found = _find_enemy(turn_order(fight, characters), name)
        if isinstance(found, str):
            notes.append(found)
        elif found.can_act:
            found.entry.left = True
            notes.append(f"{found.name} is out of the fight")
    write(conn, fight)
    return notes


def _end(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE campaign_state SET in_combat = 0 WHERE id = 1")
    write(conn, Combat())


def settle(conn: sqlite3.Connection) -> list[str]:
    """Clear a fight that is over. Call when all of a turn's hit points have changed."""
    fight = read(conn)
    if not _is_fighting(conn):
        if fight != Combat():
            _end(conn)
        return []
    line = turn_order(fight, character_service.read_all(conn))
    enemies = [item for item in line if item.is_enemy]
    # Without any, the Dungeon Master has not listed them, and must end the fight itself.
    if not enemies or any(item.can_act for item in enemies):
        return []
    _end(conn)
    return ["No enemies are left standing, so the fight is over"]


# --- Edits by the player -----------------------------------------------------


def _require_fight(conn: sqlite3.Connection) -> Combat:
    if not _is_fighting(conn):
        raise Conflict("There is no fight going on")
    return read(conn)


def next_turn(conn: sqlite3.Connection) -> CombatOut:
    """Move on by one combatant."""
    fight, characters = _require_fight(conn), character_service.read_all(conn)
    line = turn_order(fight, characters)
    now = current(fight, line)
    if now is None:
        raise Conflict("Nobody in the fight can act")
    index, number = _first_able(line, now[0] + 1, now[1])
    fight.active_id, fight.round = line[index].entry.id, number
    write(conn, fight)
    return to_out(fight, characters)


def end_fight(conn: sqlite3.Connection) -> None:
    _require_fight(conn)
    _end(conn)


def change_enemy_hp(conn: sqlite3.Connection, combatant_id: int, delta: int) -> CombatOut:
    """Correct an enemy's hit points, which can also bring them back.

    The fight goes on until the next reply, so that a mistake can be corrected again.
    """
    fight = _require_fight(conn)
    entry = next((item for item in fight.combatants if item.id == combatant_id), None)
    if entry is None or entry.monster is None:
        raise NotFound("Enemy not found")
    monster = entry.monster
    monster.hp_current = max(0, min(monster.hp_current + delta, monster.hp_max))
    write(conn, fight)
    return to_out(fight, character_service.read_all(conn))


def remove_character(conn: sqlite3.Connection, character_id: int) -> None:
    """Forget a deleted character, as SQLite may give the id to someone new."""
    fight = read(conn)
    gone = next((item for item in fight.combatants if item.character_id == character_id), None)
    if gone is None or gone.monster is not None:
        return
    if gone.id == fight.active_id:
        others = [item for item in character_service.read_all(conn) if item.id != character_id]
        line = turn_order(fight, others)
        now = current(fight, line)
        fight.active_id = line[now[0]].entry.id if now else None
        fight.round = now[1] if now else fight.round
    fight.combatants.remove(gone)
    write(conn, fight)
