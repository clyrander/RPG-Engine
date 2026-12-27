/** The party in the drawer: a card with the full sheet for each character. */

import { api, runAction } from "./api.js";
import { createPortrait, portraitActions } from "./avatars.js";
import { closeCharacterForm, openCharacterForm, setUpCharacterForm } from "./characterform.js";
import { renderCondition } from "./combat.js";
import { actions, button, element, stats } from "./dom.js";
import { openLevelUp, setUpLevelUp } from "./levelup.js";

const $ = (selector) => document.querySelector(selector);
const error = $("#drawer-error");

const ROLES = { pc: "Player character", companion: "Companion", npc: "NPC" };

let url = "";
let onChange = () => {};
const openSheets = new Set(); // ids, as new state replaces the cards

const signed = (number) => (number < 0 ? `−${-number}` : `+${number}`);

function deleteCharacter(character) {
  if (!confirm(`Delete ${character.name}? The character sheet cannot be restored.`)) return;
  runAction(error, async () => {
    await api("DELETE", `${url}/characters/${character.id}`);
    closeCharacterForm(character.id);
    onChange();
  });
}

// --- The sheet --------------------------------------------------------------

function section(title, ...content) {
  const node = element("section", "sheet-section");
  node.append(element("h3", "", title), ...content);
  return node;
}

function overview(character) {
  const { level, xp, next_level_xp: next, hit_dice_remaining: dice } = character;
  const values = [
    ["Armor class", character.ac],
    ["Proficiency", signed(character.proficiency_bonus)],
    ["Hit dice", `${dice}/${level}`],
    ["XP", next === null ? xp : `${xp}/${next}`],
  ];
  if (character.spell_save_dc !== null) {
    values.push(["Spell DC", character.spell_save_dc]);
    values.push(["Spell attack", signed(character.spell_attack)]);
  }
  return stats(values);
}

/** One dot marks proficiency and two mark expertise. */
function skillLabel(character, skill) {
  if (character.expertise.includes(skill)) return `${skill} ••`;
  return character.skill_proficiencies.includes(skill) ? `${skill} •` : skill;
}

function spellLines(spells) {
  const levels = [...new Set(spells.map((spell) => spell.level))].sort((a, b) => a - b);
  return levels.map((level) => {
    const names = spells.filter((spell) => spell.level === level).map((spell) => spell.name);
    return element("p", "", `${level === 0 ? "Cantrips" : `Level ${level}`}: ${names.join(", ")}`);
  });
}

function renderSheet(character) {
  const sheet = element("details", "sheet");
  sheet.open = openSheets.has(character.id);
  sheet.addEventListener("toggle", () => {
    if (sheet.open) openSheets.add(character.id);
    else openSheets.delete(character.id);
  });
  const { abilities, ability_modifiers: modifiers, saves, skills } = character;
  sheet.append(
    element("summary", "", "Character sheet"),
    overview(character),
    section("Portrait", ...portraitActions(character, error, onChange)),
    section(
      "Abilities",
      stats(Object.keys(modifiers).map((name) => [`${name} ${abilities[name]}`, signed(modifiers[name])])),
    ),
    section(
      "Saving throws",
      stats(
        Object.entries(saves).map(([name, value]) => [
          character.save_proficiencies.includes(name) ? `${name} •` : name,
          signed(value),
        ]),
      ),
    ),
    section(
      "Skills",
      stats(
        Object.entries(skills).map(([name, value]) => [skillLabel(character, name), signed(value)]),
        "stats stats-rows",
      ),
      element("p", "muted small", "• proficient, •• expertise"),
    ),
  );

  const slots = Object.entries(character.spell_slots);
  if (slots.length > 0) {
    const left = slots.map(([level, slot]) => [`Level ${level}`, `${slot.current}/${slot.max}`]);
    sheet.append(section("Spell slots left", stats(left)));
  }
  const uses = Object.entries(character.feature_uses);
  if (uses.length > 0) {
    const left = uses.map(([name, use]) => [name, `${use.current}/${use.max}`]);
    sheet.append(section("Feature uses left", stats(left, "stats stats-rows")));
  }
  if (character.spells.length > 0) sheet.append(section("Spells", ...spellLines(character.spells)));
  for (const [title, text] of [
    ["Features", character.unlocked_features.join(", ")],
    ["Species traits", character.species_traits.join(", ")],
    ["Languages", character.languages],
    ["Appearance", character.visual_prompt],
    ["Personality", character.personality],
    ["Backstory", character.backstory],
    ["Secrets and goals", character.secrets],
    ["Attitude", character.trust_note],
    ["Romance", character.role === "companion" && character.romanceable ? "Open to romance" : ""],
  ]) {
    if (text) sheet.append(section(title, element("p", "sheet-text", text)));
  }
  return sheet;
}

// --- The card ---------------------------------------------------------------

function renderHitPoints(character) {
  const { hp_current: current, hp_max: max, temp_hp: temporary } = character;
  const row = element("div", "hit-points");
  const bar = element("progress", "");
  bar.max = max;
  bar.value = current;
  bar.setAttribute("aria-hidden", "true"); // the text says the same
  const extra = temporary > 0 ? ` + ${temporary} temporary` : "";
  row.append(element("p", "small", `${current}/${max} HP${extra}`), bar);
  if (character.condition !== "up") row.append(renderCondition(character));
  return row;
}

function renderCharacter(character) {
  const row = element("li", "entry");
  row.dataset.class = character.class_name;
  const title = element("p", "entry-title", character.name);
  title.append(element("span", "entry-count", `Level ${character.level}`));
  const { role, species, class_name: className, subclass } = character;
  const about = [ROLES[role], species, className, subclass];
  // Always possible below the highest level, as a milestone needs no XP.
  const levelUp = button(
    "Level up",
    `Level up ${character.name}`,
    () => openLevelUp(character),
    character.can_level_up ? "primary" : "",
  );
  const heading = element("div", "entry-heading");
  const names = element("div", "");
  names.append(title, element("p", "muted small", about.filter(Boolean).join(" · ")));
  heading.append(createPortrait(character.name, character.avatar_path), names);
  row.append(
    heading,
    renderHitPoints(character),
    renderSheet(character),
    actions(
      ...(character.next_level_xp === null ? [] : [levelUp]),
      button("Edit", `Edit ${character.name}`, () => openCharacterForm(character)),
      button("Delete", `Delete ${character.name}`, () => deleteCharacter(character), "danger"),
    ),
  );
  return row;
}

/** Show the party from new state. An open form is left alone. */
export function showCharacters(characters) {
  $("#character-list").replaceChildren(...characters.map(renderCharacter));
  $("#party-empty").hidden = characters.length > 0;
  const ready = characters.some((character) => character.can_level_up);
  $("#party-button").classList.toggle("has-news", ready);
  $("#party-button").setAttribute("aria-label", ready ? "Party, level-up ready" : "Party");
}

/** Connect the party. changed runs after an edit has been saved. */
export function setUpCharacters(campaignUrl, changed) {
  url = campaignUrl;
  onChange = changed;
  $("#character-add").addEventListener("click", () => openCharacterForm());
  setUpCharacterForm(campaignUrl, changed);
  setUpLevelUp(campaignUrl, changed);
}
