/** The dialog for levelling a character up. The server decides what a level brings. */

import { api, handleSubmit, runAction, showMessage } from "./api.js";
import { isEditing } from "./characterform.js";
import { element } from "./dom.js";
import { fetchRules, parseSpells, toLines } from "./rules.js";

const $ = (selector) => document.querySelector(selector);
const dialog = $("#levelup-dialog");
const form = $("#levelup-form");
const fields = form.elements;
const spellList = $("#levelup-spell-list");

let url = "";
let onChange = () => {};
let rules = null;
let character = null;
let level = null; // what the next level brings

/** Hidden fields must also be disabled, or the browser refuses to submit the form. */
function toggle(node, input, visible) {
  node.hidden = !visible;
  input.disabled = !visible;
}

// --- Feats ------------------------------------------------------------------

/** The same limits as the server has for feats outside the rules. */
function ownFeat() {
  const abilities = Object.keys(character.abilities);
  return { abilities, increase: 2, max_score: level.to_level >= 19 ? 30 : 20 };
}

function showFeat() {
  const name = fields.feat.value;
  const { abilities, increase, max_score: max } = name ? level.feats[name] : ownFeat();
  toggle($("#levelup-own-feat"), fields.own_feat, !name);
  $("#levelup-increases").hidden = increase === 0;
  $("#levelup-increase-hint").textContent =
    increase === 0
      ? "This feat does not raise any ability scores."
      : `Raise ability scores by ${name ? "" : "up to "}${increase} in total.`;
  for (const [ability, score] of Object.entries(character.abilities)) {
    const room = abilities.includes(ability) ? Math.min(increase, max - score) : 0;
    const select = fields[`increase-${ability}`];
    select.replaceChildren(new Option("–", 0));
    for (let points = 1; points <= room; points++) select.append(new Option(`+${points}`, points));
    select.disabled = room <= 0;
    dialog.querySelector(`[data-score="${ability}"]`).textContent = `${ability} ${score}`;
  }
}

function showFeats() {
  // The feats that need the highest level come first, such as Epic Boons at level 19.
  const names = Object.keys(level.feats).sort(
    (a, b) => rules.feats[b].min_level - rules.feats[a].min_level,
  );
  const options = names.map((name) => new Option(name, name));
  fields.feat.replaceChildren(...options, new Option("A feat of my own…", ""));
  fields.feat.selectedIndex = 0;
  showFeat();
}

function readIncreases() {
  const chosen = Object.keys(character.abilities)
    .map((ability) => [ability, Number(fields[`increase-${ability}`].value)])
    .filter(([, points]) => points > 0);
  return Object.fromEntries(chosen);
}

// --- Spells -----------------------------------------------------------------

const count = (number, word) => `${number} new ${word}${number === 1 ? "" : "s"}`;

function showSpells() {
  const gained = [];
  if (level.new_cantrips > 0) gained.push(count(level.new_cantrips, "cantrip"));
  if (level.new_spells > 0) {
    gained.push(`${count(level.new_spells, "spell")} of up to level ${level.highest_spell_level}`);
  }
  $("#levelup-spell-hint").textContent =
    `This level brings ${gained.join(" and ") || "no new spells"}. ` +
    "You can also change spells later by editing the sheet.";

  const known = new Set(character.spells.map((spell) => spell.name.toLowerCase()));
  const lists = rules.classes[character.class_name].spellcasting.spells;
  spellList.replaceChildren(new Option("Add from the class list…", ""));
  for (const [spellLevel, names] of lists.slice(0, level.highest_spell_level + 1).entries()) {
    const left = names.filter((name) => !known.has(name.toLowerCase()));
    if (left.length === 0) continue;
    const group = element("optgroup", "");
    group.label = spellLevel === 0 ? "Cantrips" : `Level ${spellLevel}`;
    group.append(...left.map((name) => new Option(name, `${spellLevel} ${name}`)));
    spellList.append(group);
  }
}

function addSpell() {
  const lines = toLines(fields.spells.value);
  if (spellList.value && !lines.includes(spellList.value)) lines.push(spellList.value);
  fields.spells.value = lines.join("\n");
  spellList.value = "";
}

// --- Opening and saving -----------------------------------------------------

function show() {
  form.reset();
  showMessage($("#levelup-error"), "");
  $("#levelup-title").textContent = `${character.name}: level ${level.to_level}`;
  $("#levelup-milestone").hidden = level.has_enough_xp;
  $("#levelup-gains").textContent = `+${level.hit_points} maximum HP and one more hit die.`;
  $("#levelup-features").textContent = `New features: ${level.features.join(", ")}`;
  $("#levelup-features").hidden = level.features.length === 0;

  toggle($("#levelup-subclass"), fields.subclass, level.needs_subclass);
  const subclasses = Object.keys(rules.classes[character.class_name].subclasses);
  $("#levelup-subclasses").replaceChildren(...subclasses.map((name) => new Option(name, name)));
  toggle($("#levelup-feat"), $("#levelup-feat"), level.needs_feat);
  if (level.needs_feat) showFeats();
  const casts = level.highest_spell_level > 0;
  toggle($("#levelup-spells"), $("#levelup-spells"), casts);
  if (casts) showSpells();
  if (!dialog.open) dialog.showModal();
}

export function openLevelUp(chosen) {
  return runAction($("#drawer-error"), async () => {
    // Saving that form afterwards could undo parts of the new level.
    if (isEditing(chosen.id)) throw new Error("Save or cancel your changes to the sheet first.");
    const path = `${url}/characters/${chosen.id}/level-up`;
    const [brings, tables] = await Promise.all([api("GET", path), fetchRules()]);
    [character, level, rules] = [chosen, brings, tables];
    show();
  });
}

async function save() {
  const choices = { to_level: level.to_level };
  if (level.needs_subclass) choices.subclass = fields.subclass.value;
  if (level.needs_feat) {
    choices.feat = fields.feat.value || fields.own_feat.value;
    choices.increases = readIncreases();
  }
  if (level.highest_spell_level > 0) choices.spells = parseSpells(fields.spells.value);
  await api("POST", `${url}/characters/${character.id}/level-up`, choices);
  dialog.close();
  onChange();
}

/** Connect the dialog. changed runs after a character has levelled up. */
export function setUpLevelUp(campaignUrl, changed) {
  url = campaignUrl;
  onChange = changed;
  fields.feat.addEventListener("change", showFeat);
  spellList.addEventListener("change", addSpell);
  $("#levelup-cancel").addEventListener("click", () => dialog.close());
  handleSubmit(form, $("#levelup-error"), save);
}
