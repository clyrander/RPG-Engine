/** The form for creating and editing a character. */

import { api, handleSubmit, runAction } from "./api.js";
import { element } from "./dom.js";
import {
  ABILITIES,
  fetchRules,
  parseSpells,
  skillHint,
  standardArray,
  toLines,
} from "./rules.js";
import { connectSpecies } from "./species.js";

const $ = (selector) => document.querySelector(selector);
const form = $("#character-form");
const fields = form.elements;
const error = $("#drawer-error");
const editFields = $("#character-edit-fields");

const TEXTS = [
  "name",
  "role",
  "class_name",
  "subclass",
  "languages",
  "visual_prompt",
  "personality",
  "backstory",
  "secrets",
  "trust_note",
  "starting_disposition",
  "lora_name",
  "lora_trigger",
];
// The rules fill these in for a new character.
const CURRENT = [
  "xp",
  "hp_current",
  "hp_max",
  "temp_hp",
  "hit_dice_remaining",
  "death_save_successes",
  "death_save_failures",
];
const NUMBERS = ["level", "ac", ...CURRENT];

let url = "";
let onChange = () => {};
let rules = null;
let species = null;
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
  const subclasses = Object.keys(rules.classes[name].subclasses);
  $("#skill-hint").textContent = skillHint(name);
  $("#subclass-options").replaceChildren(
    ...subclasses.map((subclass) => new Option(subclass, subclass)),
  );
}

function showRole() {
  $("#companion-fields").hidden = fields.role.value !== "companion";
}

async function loadRules() {
  if (rules) return;
  const loaded = await fetchRules();
  if (rules) return; // the button was pressed twice
  rules = loaded;
  fields.class_name.replaceChildren(...Object.keys(rules.classes).map((name) => new Option(name)));
  $("#skill-fields").replaceChildren(...Object.keys(rules.skills).map(skillField));
  const { species: select, own_species: own, languages } = fields;
  species = connectSpecies({ select, own, languages, traits: $("#species-traits") }, rules);
}

function useStandardArray() {
  for (const [ability, score] of Object.entries(standardArray(fields.class_name.value))) {
    fields[`ability-${ability}`].value = score;
  }
}

// --- Reading and filling the form -------------------------------------------

const oneLine = (text) => text.replace(/\s+/g, " ");

/** What is used of each kind, from fields that show what is left. */
function readUsed(container) {
  const used = {};
  for (const input of container.querySelectorAll("input")) {
    const count = Number(input.max) - Number(input.value);
    if (count > 0) used[input.dataset.key] = count;
  }
  return used;
}

function readForm() {
  const values = {};
  for (const name of TEXTS) values[name] = fields[name].value.trim();
  for (const name of NUMBERS) values[name] = Number(fields[name].value);
  values.subclass ||= null;
  values.lora_name ||= null;
  values.lora_trigger ||= null;
  // An empty field is the default, not zero.
  values.lora_weight = Number(fields.lora_weight.value || fields.lora_weight.defaultValue);
  values.species = species.read();
  values.romanceable = fields.romanceable.checked;
  values.abilities = Object.fromEntries(
    ABILITIES.map((ability) => [ability, Number(fields[`ability-${ability}`].value)]),
  );
  const skills = Object.keys(rules.skills);
  const training = (skill) => Number(fields[`skill-${skill}`].value);
  values.skill_proficiencies = skills.filter((skill) => training(skill) >= 1);
  values.expertise = skills.filter((skill) => training(skill) === 2);
  values.save_proficiencies = ABILITIES.filter((ability) => fields[`save-${ability}`].checked);
  values.unlocked_features = toLines(fields.unlocked_features.value);
  values.spells = parseSpells(fields.spells.value);
  values.spell_slots_used = readUsed($("#slot-fields"));
  values.features_used = readUsed($("#use-fields"));
  return values;
}

function leftField(key, name, { current, max }) {
  const label = element("label", "", `${name} (of ${max})`);
  const input = element("input", "");
  Object.assign(input, { type: "number", min: 0, max, required: true });
  input.inputMode = "numeric";
  input.value = current;
  input.dataset.key = key;
  label.append(input);
  return label;
}

function fill(character) {
  for (const name of [...TEXTS, ...NUMBERS]) fields[name].value = character[name] ?? "";
  fields.hit_dice_remaining.max = character.level;
  fields.romanceable.checked = character.romanceable;
  fields.lora_weight.value = character.lora_weight;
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
    fields.ac.required = Boolean(character);
    editFields.hidden = !character;
    editFields.disabled = !character;
    const slots = Object.entries(character?.spell_slots ?? {});
    $("#slot-title").hidden = slots.length === 0;
    $("#slot-fields").replaceChildren(
      ...slots.map(([level, left]) => leftField(level, `Level ${level}`, left)),
    );
    const uses = Object.entries(character?.feature_uses ?? {});
    $("#use-title").hidden = uses.length === 0;
    $("#use-fields").replaceChildren(...uses.map(([name, left]) => leftField(name, name, left)));
    if (character) fill(character);
    species.write(character?.species ?? "");
    showRole();
    showClass();
    opened = character && readForm();
    $("#character-save").textContent = character ? "Save" : "Create";
    form.hidden = false;
    fields.name.focus();
  });
}

export const isEditing = (id) => editing?.id === id;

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
    for (const name of CURRENT) delete values[name];
    if (!fields.ac.value) delete values.ac;
    delete values.save_proficiencies;
    delete values.unlocked_features;
    delete values.spell_slots_used;
    delete values.features_used;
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
  fields.role.addEventListener("change", showRole);
  $("#standard-array").addEventListener("click", useStandardArray);
  $("#character-cancel").addEventListener("click", () => closeCharacterForm());
  handleSubmit(form, error, save);
}
