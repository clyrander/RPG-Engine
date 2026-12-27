/** The party of a new campaign: the player's character and any companions. */

import { element } from "./dom.js";
import { nameKey } from "./draft.js";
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

const MAX_BACKSTORY = 2000; // the same as Note in schemas/common.py

let rules = null;
let campaign = null; // what the blueprint says about its characters
const owners = new WeakMap(); // backstory tie -> the card it is given to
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

// --- What the campaign asks for ---------------------------------------------

const isOutside = ({ mode, names }, isListed) =>
  (mode === "allow" && !names.some(isListed)) || (mode === "forbid" && names.some(isListed));

function showNote(card, name, text) {
  const note = field(card, name);
  note.textContent = text;
  note.hidden = !text;
}

/** Flag choices that do not fit the campaign. They are never replaced, as the player may
 *  prefer to change the limits. */
function checkCard(card) {
  const { classes, species: speciesLimit, cast } = campaign;
  const select = field(card, "class_name");
  const isBarred = (name) => isOutside(classes, (item) => item === name);
  for (const option of select.options) option.disabled = option.value && isBarred(option.value);
  const barred = select.value && isBarred(select.value);
  const problem = barred ? `${select.value} is not allowed in this campaign.` : "";
  select.setCustomValidity(problem);
  showNote(card, "class-note", problem);

  const own = species.get(card).read();
  const isOdd = own && isOutside(speciesLimit, (item) => nameKey(item) === nameKey(own));
  // The server allows it, so this is only advice.
  showNote(card, "species-note", isOdd ? `${own} does not fit this campaign's guidelines.` : "");

  const name = field(card, "name");
  const taken = cast.has(nameKey(name.value));
  // Without saying who it is, as they may be a secret.
  const clash = taken ? "This name is already used in the campaign. Choose another." : "";
  name.setCustomValidity(clash);
  showNote(card, "name-note", clash);
}

const nameOf = (card, index) =>
  field(card, "name").value.trim() || (index === 0 ? "Your character" : `Companion ${index}`);

/** Offer each tie to everyone in the party. */
function showTies() {
  const cards = [...list.children];
  const options = () => [
    new Option("Nobody", ""),
    ...cards.map((card, index) => new Option(nameOf(card, index), index)),
  ];
  $("#party-ties").hidden = campaign.ties.length === 0;
  $("#tie-list").replaceChildren(
    ...campaign.ties.map((tie) => {
      const label = element("label", "", tie.text);
      if (tie.for) label.append(element("span", "muted small", `Suits ${tie.for}`));
      const select = element("select", "");
      select.append(...options());
      const index = cards.indexOf(owners.get(tie));
      select.value = index < 0 ? "" : index;
      select.addEventListener("change", () => {
        if (select.value) owners.set(tie, cards[Number(select.value)]);
        else owners.delete(tie);
      });
      label.append(select);
      return label;
    }),
  );
}

function withTies(card, backstory) {
  const ties = campaign.ties.filter((tie) => owners.get(tie) === card).map((tie) => tie.text);
  const text = [backstory, ...ties].filter(Boolean).join("\n\n");
  const extra = [...text].length - MAX_BACKSTORY;
  if (extra > 0) {
    const name = nameOf(card, [...list.children].indexOf(card));
    throw new Error(`${name}: with its ties, the backstory is ${extra} characters too long.`);
  }
  return text;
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
    checkCard(card);
  });
  field(card, "name").addEventListener("input", showTies);
  const remove = field(card, "remove");
  remove.hidden = role === "pc";
  remove.addEventListener("click", () => {
    card.remove();
    updateAddButton();
    showTies();
    addButton.focus();
  });

  list.append(card);
  showClass(card);
  showLevel(card);
  checkCard(card);
  updateAddButton();
  showTies();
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
    backstory: withTies(card, field(card, "backstory").value.trim()),
    secrets: field(card, "secrets").value.trim(),
    // Hidden and unchanged for the player's own character.
    starting_disposition: field(card, "starting_disposition").value,
    romanceable: field(card, "romanceable").checked,
  };
}

export const readParty = () => [...list.children].map(readMember);

/** Whether the player has begun to describe someone. */
export const hasParty = () =>
  [...list.children].some((card) => field(card, "name").value || field(card, "class_name").value);

function showGuide(name, text) {
  $(`#guide-${name}`).textContent = text;
  $(`#guide-${name}`).parentElement.hidden = !text;
}

/** Show the forms, with what the blueprint says about its characters. */
export async function openParty({ players, npcs }) {
  rules ??= await fetchRules();
  campaign = {
    classes: players.classes,
    species: players.species,
    ties: players.backstory_ties,
    cast: new Set(npcs.map((npc) => nameKey(npc.name))),
  };
  showGuide("session", players.session_zero);
  showGuide("characters", players.character_guidance);
  if (list.children.length === 0) addMember("pc");
  for (const card of list.children) checkCard(card);
  showTies();
}

export function setUpParty() {
  addButton.addEventListener("click", () => field(addMember("companion"), "name").focus());
}
