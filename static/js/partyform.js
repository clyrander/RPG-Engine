/** The party of a new campaign: the player's character and any companions. */

import { element } from "./dom.js";
import {
  ABILITIES,
  POINT_BUY,
  fetchRules,
  pointsSpent,
  skillCount,
  skillHint,
  standardArray,
  suggestSkills,
} from "./rules.js";
import { connectSpecies } from "./species.js";

const $ = (selector) => document.querySelector(selector);
const list = $("#party-members");
const addButton = $("#add-companion");

const MAX_PARTY = 12; // the same as in schemas/campaigns.py
const SUBCLASS_LEVEL = 3;

let rules = null;
let made = 0;
const species = new WeakMap(); // card -> how to read its species

const field = (card, name) => card.querySelector(`[data-field="${name}"]`);
const ability = (card, name) => card.querySelector(`[data-ability="${name}"]`);
const skillBoxes = (card) => [...card.querySelectorAll("[data-skill]")];

function skillField(skill) {
  const label = element("label", "check");
  const box = element("input", "");
  box.type = "checkbox";
  box.dataset.skill = skill;
  label.append(box, skill);
  return label;
}

const chosenSkills = (card) =>
  skillBoxes(card)
    .filter((box) => box.checked)
    .map((box) => box.dataset.skill);

function showSkillCount(card) {
  const className = field(card, "class_name").value;
  const line = field(card, "skill-count");
  line.hidden = !className;
  if (className) {
    line.textContent = skillCount(className, species.get(card).read(), chosenSkills(card));
  }
}

// --- Point Buy --------------------------------------------------------------

const isPointBuy = (card) => field(card, "point-buy").getAttribute("aria-pressed") === "true";
const scoresOf = (card) => ABILITIES.map((name) => Number(ability(card, name).value));

/** Show what is left, and stop the form from being sent when too much is spent. */
function showPoints(card) {
  const active = isPointBuy(card);
  const left = POINT_BUY.points - pointsSpent(scoresOf(card));
  const line = field(card, "points");
  line.hidden = !active;
  line.classList.toggle("error", left < 0);
  line.textContent = `Points left: ${left} of ${POINT_BUY.points}`;
  const problem = active && left < 0 ? `Point Buy: ${-left} points too many are spent.` : "";
  ability(card, ABILITIES[0]).setCustomValidity(problem);
}

function togglePointBuy(card) {
  const active = !isPointBuy(card);
  field(card, "point-buy").setAttribute("aria-pressed", String(active));
  const { points, min, max } = POINT_BUY;
  const inputs = ABILITIES.map((name) => ability(card, name));
  for (const input of inputs) {
    input.min = active ? min : 1;
    input.max = active ? max : 30;
    if (active) input.value = Math.min(max, Math.max(min, Number(input.value)));
  }
  // Scores that cost too much are of no use as a start.
  if (active && pointsSpent(scoresOf(card)) > points) {
    for (const input of inputs) input.value = min;
  }
  showPoints(card);
}

function quickFill(card) {
  const className = field(card, "class_name").value;
  const scores = standardArray(className);
  for (const name of ABILITIES) ability(card, name).value = scores[name];
  const skills = suggestSkills(className, scores);
  for (const box of skillBoxes(card)) box.checked = skills.includes(box.dataset.skill);
  // Until something is changed by hand, another class fills them in again.
  card.dataset.quick = "true";
  showPoints(card);
  showSkillCount(card);
}

function showClass(card) {
  const className = field(card, "class_name").value;
  field(card, "quick-fill").disabled = !className;
  field(card, "skill-hint").textContent = className ? skillHint(className) : "";
  const subclasses = className ? Object.keys(rules.classes[className].subclasses) : [];
  card.querySelector("datalist").replaceChildren(
    ...subclasses.map((name) => new Option(name, name)),
  );
  if (className && card.dataset.quick) quickFill(card);
  showSkillCount(card);
}

const canHaveSubclass = (card) => Number(field(card, "level").value) >= SUBCLASS_LEVEL;

function showLevel(card) {
  field(card, "subclass-field").hidden = !canHaveSubclass(card);
}

function updateAddButton() {
  addButton.disabled = list.children.length >= MAX_PARTY;
}

function addMember(role) {
  const card = document.importNode($("#member-template").content, true).firstElementChild;
  made += 1;
  // The template is used several times, but an id only once.
  for (const name of ["id", "popovertarget", "list"]) {
    for (const node of card.querySelectorAll(`[${name}]`)) {
      node.setAttribute(name, `${node.getAttribute(name)}-${made}`);
    }
  }
  card.dataset.role = role;
  field(card, "title").textContent = role === "pc" ? "Your character" : "Companion";
  const names = Object.keys(rules.classes);
  field(card, "class_name").append(...names.map((name) => new Option(name, name)));
  field(card, "skills").append(...Object.keys(rules.skills).map(skillField));
  field(card, "companion-fields").hidden = role !== "companion";
  const speciesFields = {
    select: field(card, "species"),
    own: field(card, "own-species"),
    languages: field(card, "languages"),
    traits: field(card, "species-traits"),
  };
  species.set(card, connectSpecies(speciesFields, rules));

  field(card, "point-buy").addEventListener("click", () => togglePointBuy(card));
  field(card, "class_name").addEventListener("change", () => showClass(card));
  field(card, "level").addEventListener("input", () => showLevel(card));
  field(card, "quick-fill").addEventListener("click", () => quickFill(card));
  card.addEventListener("input", ({ target }) => {
    if (target.matches("[data-ability], [data-skill]")) delete card.dataset.quick;
    showPoints(card);
    showSkillCount(card);
  });
  const remove = field(card, "remove");
  remove.hidden = role === "pc";
  remove.addEventListener("click", () => {
    card.remove();
    updateAddButton();
    addButton.focus();
  });

  list.append(card);
  showClass(card);
  showLevel(card);
  updateAddButton();
  return card;
}

function readMember(card) {
  return {
    role: card.dataset.role,
    name: field(card, "name").value.trim(),
    class_name: field(card, "class_name").value,
    level: Number(field(card, "level").value),
    subclass: (canHaveSubclass(card) && field(card, "subclass").value.trim()) || null,
    abilities: Object.fromEntries(
      ABILITIES.map((name) => [name, Number(ability(card, name).value)]),
    ),
    skill_proficiencies: chosenSkills(card),
    species: species.get(card).read(),
    languages: field(card, "languages").value.trim(),
    personality: field(card, "personality").value.trim(),
    backstory: field(card, "backstory").value.trim(),
    secrets: field(card, "secrets").value.trim(),
    // Hidden and unchanged for the player's own character.
    starting_disposition: field(card, "starting_disposition").value,
    romanceable: field(card, "romanceable").checked,
  };
}

export const readParty = () => [...list.children].map(readMember);

/** Whether the player has begun to describe someone. */
export const hasParty = () => readParty().some((member) => member.name || member.class_name);

/** Fetch the rules and show the first form, once. */
export async function openParty() {
  if (rules) return;
  rules = await fetchRules();
  if (list.children.length === 0) addMember("pc");
}

export function setUpParty() {
  addButton.addEventListener("click", () => field(addMember("companion"), "name").focus());
}
