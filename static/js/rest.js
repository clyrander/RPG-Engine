/** Short and Long Rests: the buttons in the party view and the dialog with the choices. */

import { element } from "./dom.js";

const $ = (selector) => document.querySelector(selector);
const dialog = $("#rest-dialog");
const form = $("#rest-form");

const TITLES = { short_rest: "Short Rest", long_rest: "Long Rest" };
const HINTS = {
  short_rest:
    "An hour of rest. Spend Hit Dice to regain hit points. Dice you turn out not to need are kept.",
  long_rest: "Eight hours of rest. Hit points, Hit Dice, spell slots and features are restored.",
};

let party = [];
let kind = "short_rest";

function hitDiceField(character) {
  const { id, name, hp_current: current, hp_max: max, hit_dice_remaining: dice } = character;
  const label = element("label", "", `${name}: ${current}/${max} HP, ${dice} Hit Dice left`);
  const input = element("input", "");
  Object.assign(input, { type: "number", min: 0, max: dice, value: 0, required: true });
  input.inputMode = "numeric";
  input.dataset.id = id;
  // Nothing to gain at full health, and nobody rests at 0 hit points.
  input.disabled = dice === 0 || current === 0 || current >= max;
  label.append(input);
  return label;
}

function open(chosen) {
  kind = chosen;
  const isShort = kind === "short_rest";
  form.reset();
  $("#rest-title").textContent = TITLES[kind];
  $("#rest-hint").textContent = HINTS[kind];
  $("#rest-dice").replaceChildren(...(isShort ? party.map(hitDiceField) : []));
  $("#rest-recover").hidden = !isShort;
  dialog.showModal();
}

function readChoices(narrate) {
  const choices = { kind, narrate };
  if (kind === "short_rest") {
    const inputs = [...$("#rest-dice").querySelectorAll("input:enabled")];
    choices.hit_dice = Object.fromEntries(
      inputs.map((input) => [input.dataset.id, Number(input.value)]),
    );
    choices.recover = form.elements.recover.checked;
  }
  return choices;
}

/** Show the buttons when there is a party that can rest. */
export function showRest({ in_combat: inCombat, characters }) {
  party = characters.filter((character) => character.role !== "npc");
  const dying = party.some((character) => character.condition === "dying");
  $("#rest-buttons").hidden = party.length === 0 || inCombat || dying;
}

/** Connect the buttons. onRest gets the choices, as POST /rest wants them. */
export function setUpRest(onRest) {
  $("#short-rest").addEventListener("click", () => open("short_rest"));
  $("#long-rest").addEventListener("click", () => open("long_rest"));
  $("#rest-cancel").addEventListener("click", () => dialog.close());
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const choices = readChoices(event.submitter?.value === "scene");
    dialog.close();
    onRest(choices);
  });
}
