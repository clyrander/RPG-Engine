/** The form for creating and editing a character. */

import { api, handleSubmit, runAction } from "./api.js";
import { element } from "./dom.js";

const $ = (selector) => document.querySelector(selector);
const form = $("#character-form");
const fields = form.elements;
const error = $("#drawer-error");
const editFields = $("#character-edit-fields");

const ABILITIES = ["STR", "DEX", "CON", "INT", "WIS", "CHA"];
const STANDARD_ARRAY = [15, 14, 13, 12, 10, 8];
const TEXTS = ["name", "role", "class_name", "subclass", "visual_prompt", "trust_note"];
const NUMBERS = ["level", "ac", "xp", "hp_current", "hp_max", "temp_hp", "hit_dice_remaining"];

let url = "";
let onChange = () => {};
let rules = null;
let editing = null;
let opened = null; // what the form held when it was opened

// --- Choices from the rules -------------------------------------------------

function skillField(skill) {
  const label = element("label", "", skill);
  const select = element("select", "");
  select.name = `skill-${skill}`;
  select.append(new Option("–", 0), new Option("Proficient", 1), new Option("Expertise", 2));
  label.append(select);
  return label;
}

function showClass() {
  const name = fields.class_name.value;
  const { skill_count: count, skill_choices: choices, subclasses } = rules.classes[name];
  const all = choices.length === Object.keys(rules.skills).length;
  $("#skill-hint").textContent =
    `${name}: ${count} of ${all ? "any skills" : choices.join(", ")}, plus any from your background.`;
  $("#subclass-options").replaceChildren(
    ...Object.keys(subclasses).map((subclass) => new Option(subclass, subclass)),
  );
}

async function loadRules() {
  if (rules) return;
  const loaded = await api("GET", "/api/rules/dnd5e");
  if (rules) return; // the button was pressed twice
  rules = loaded;
  fields.class_name.replaceChildren(...Object.keys(rules.classes).map((name) => new Option(name)));
  $("#skill-fields").replaceChildren(...Object.keys(rules.skills).map(skillField));
}

/** The highest scores go to the class's main abilities and then Constitution. */
function useStandardArray() {
  const main = rules.classes[fields.class_name.value].primary_abilities;
  const order = [...new Set([...main, "CON", "DEX", "WIS", "CHA", "INT", "STR"])];
  order.forEach((ability, index) => {
    fields[`ability-${ability}`].value = STANDARD_ARRAY[index];
  });
}

// --- Reading and filling the form -------------------------------------------

const oneLine = (text) => text.replace(/\s+/g, " ");
const lines = (name) => fields[name].value.split("\n").map((line) => line.trim()).filter(Boolean);

/** Read "3 Fireball". The level may be left out for spells in the rules. */
function parseSpell(line) {
  const match = line.match(/^([0-9])[\s:.]+(.+)$/);
  if (match) return { name: match[2], level: Number(match[1]) };
  for (const { spellcasting } of Object.values(rules.classes)) {
    for (const [level, names] of (spellcasting?.spells ?? []).entries()) {
      const name = names.find((item) => item.toLowerCase() === line.toLowerCase());
      if (name) return { name, level };
    }
  }
  throw new Error(`Write the spell level first, such as “3 ${line}”. Cantrips are level 0.`);
}

function readForm() {
  const values = {};
  for (const name of TEXTS) values[name] = fields[name].value.trim();
  for (const name of NUMBERS) values[name] = Number(fields[name].value);
  values.subclass ||= null;
  values.abilities = Object.fromEntries(
    ABILITIES.map((ability) => [ability, Number(fields[`ability-${ability}`].value)]),
  );
  const skills = Object.keys(rules.skills);
  const training = (skill) => Number(fields[`skill-${skill}`].value);
  values.skill_proficiencies = skills.filter((skill) => training(skill) >= 1);
  values.expertise = skills.filter((skill) => training(skill) === 2);
  values.save_proficiencies = ABILITIES.filter((ability) => fields[`save-${ability}`].checked);
  values.unlocked_features = lines("unlocked_features");
  values.spells = lines("spells").map(parseSpell);
  values.spell_slots_used = {};
  for (const input of $("#slot-fields").querySelectorAll("input")) {
    const used = Number(input.max) - Number(input.value);
    if (used > 0) values.spell_slots_used[input.dataset.level] = used;
  }
  return values;
}

function slotField([level, slots]) {
  const label = element("label", "", `Level ${level} (of ${slots.max})`);
  const input = element("input", "");
  Object.assign(input, { type: "number", min: 0, max: slots.max, required: true });
  input.inputMode = "numeric";
  input.value = slots.current;
  input.dataset.level = level;
  label.append(input);
  return label;
}

function fill(character) {
  for (const name of [...TEXTS, ...NUMBERS]) fields[name].value = character[name] ?? "";
  fields.hit_dice_remaining.max = character.level;
  for (const ability of ABILITIES) {
    fields[`ability-${ability}`].value = character.abilities[ability];
    fields[`save-${ability}`].checked = character.save_proficiencies.includes(ability);
  }
  for (const skill of character.skill_proficiencies) {
    fields[`skill-${skill}`].value = character.expertise.includes(skill) ? 2 : 1;
  }
  fields.unlocked_features.value = character.unlocked_features.map(oneLine).join("\n");
  fields.spells.value = character.spells
    .map((spell) => `${spell.level} ${oneLine(spell.name)}`)
    .join("\n");
}

// --- Opening, closing and saving --------------------------------------------

/** Open the form for a character, or for a new one. */
export function openCharacterForm(character = null) {
  return runAction(error, async () => {
    await loadRules();
    editing = character;
    form.reset();
    // The rest of the sheet follows from class and level, so they are fixed later on.
    fields.class_name.disabled = Boolean(character);
    fields.level.disabled = Boolean(character);
    editFields.hidden = !character;
    editFields.disabled = !character;
    const slots = Object.entries(character?.spell_slots ?? {});
    $("#slot-title").hidden = slots.length === 0;
    $("#slot-fields").replaceChildren(...slots.map(slotField));
    if (character) fill(character);
    showClass();
    opened = character && readForm();
    $("#character-save").textContent = character ? "Save" : "Create";
    form.hidden = false;
    fields.name.focus();
  });
}

/** Close the form. With an id, only if that character is being edited. */
export function closeCharacterForm(id = null) {
  if (id !== null && editing?.id !== id) return;
  editing = null;
  form.hidden = true;
}

async function save() {
  const character = editing;
  const values = readForm();
  if (character) {
    // Send only what was edited, as a turn may have changed the rest meanwhile.
    const changed = Object.entries(values).filter(
      ([name, value]) => JSON.stringify(value) !== JSON.stringify(opened[name]),
    );
    if (changed.length > 0) {
      await api("PATCH", `${url}/characters/${character.id}`, Object.fromEntries(changed));
    }
  } else {
    // The rules fill these in for a new character.
    for (const name of ["xp", "hp_current", "hp_max", "temp_hp", "hit_dice_remaining"]) {
      delete values[name];
    }
    delete values.save_proficiencies;
    delete values.unlocked_features;
    delete values.spell_slots_used;
    await api("POST", `${url}/characters`, values);
  }
  if (editing === character) closeCharacterForm();
  onChange();
}

/** Connect the form. changed runs after a character has been saved. */
export function setUpCharacterForm(campaignUrl, changed) {
  url = campaignUrl;
  onChange = changed;
  fields.class_name.addEventListener("change", showClass);
  $("#standard-array").addEventListener("click", useStandardArray);
  $("#character-cancel").addEventListener("click", () => closeCharacterForm());
  handleSubmit(form, error, save);
}
