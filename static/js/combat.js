/** The strip below the header: the turn order in combat, and death saves. */

import { button, element } from "./dom.js";

const $ = (selector) => document.querySelector(selector);

const DEATH_SAVES = 3; // rules_engine.DEATH_SAVES
const CONDITIONS = { dying: "Dying", stable: "Stable", dead: "Dead", down: "Down" };

/** Three marks, of which the first are filled in. */
function marks(count, symbol, className) {
  const node = element("span", `save-marks ${className}`);
  for (let index = 0; index < DEATH_SAVES; index += 1) {
    node.append(element("span", index < count ? "filled" : "", index < count ? symbol : "○"));
  }
  return node;
}

/** The condition of someone at 0 hit points, with their death saves. NPCs make none. */
export function renderCondition(character) {
  const { condition, death_save_successes: successes, death_save_failures: failures } = character;
  const node = element("span", `condition condition-${condition}`);
  node.append(element("span", "", CONDITIONS[condition]));
  if (condition !== "down") {
    const saves = element("span", "death-saves");
    saves.setAttribute("role", "img");
    saves.setAttribute(
      "aria-label",
      `Death saves: ${successes} of ${DEATH_SAVES} successes, ${failures} of ${DEATH_SAVES} failures`,
    );
    saves.append(marks(successes, "✓", "successes"), marks(failures, "✕", "failures"));
    node.append(saves);
  }
  return node;
}

const bloodied = () => element("span", "badge", "Bloodied");

function renderMember(character) {
  const { name, class_name: className, condition, hp_current: current, hp_max: max } = character;
  const row = element("li", "combatant");
  row.dataset.class = className;
  row.append(element("span", "combatant-name", name));
  row.append(
    condition === "up" ? element("span", "", `${current}/${max} HP`) : renderCondition(character),
  );
  if (character.bloodied) row.append(bloodied());
  return row;
}

let send = null; // set by setUpCombat

function correctHp({ id, name }) {
  const answer = prompt(`${name}: hit points to add, or to remove with a minus sign`);
  if (!answer?.trim()) return;
  const delta = Number(answer);
  if (Number.isInteger(delta)) send(`/enemies/${id}/hp`, { delta });
  else alert("Enter a whole number, such as -5.");
}

const OUT = { defeated: "Defeated", left: "Out of the fight", down: "Down" };

/** An enemy, whose hit points the server never tells. */
function renderEnemy(enemy) {
  const { name, status, character_id: sheetId } = enemy;
  const row = element("li", "combatant combatant-enemy");
  // The hit points of an npc are corrected on the sheet instead.
  row.append(
    sheetId === null
      ? button(name, `${name}: correct hit points`, () => correctHp(enemy), "combatant-name")
      : element("span", "combatant-name", name),
  );
  if (status === "bloodied") row.append(bloodied());
  if (status in OUT) {
    row.classList.add("combatant-out");
    row.append(element("span", "", OUT[status]));
  }
  return row;
}

function renderCombatant(combatant, characters) {
  const sheet = characters.find((character) => character.id === combatant.character_id);
  const row = combatant.is_enemy || !sheet ? renderEnemy(combatant) : renderMember(sheet);
  const initiative = element("span", "initiative", combatant.initiative);
  initiative.title = "Initiative";
  row.prepend(initiative);
  if (combatant.is_active) {
    row.classList.add("combatant-active");
    row.setAttribute("aria-current", "true");
  }
  return row;
}

/** Show the turn order in combat, and otherwise only those at 0 hit points. */
export function showCombat({ in_combat: inCombat, combat, characters }) {
  const combatants = combat?.combatants ?? [];
  const ordered = new Set(combatants.map((combatant) => combatant.character_id));
  const party = characters.filter((character) => character.role !== "npc");
  const shown = inCombat ? party : party.filter((character) => character.condition !== "up");
  $("#combat-list").replaceChildren(
    ...combatants.map((combatant) => renderCombatant(combatant, characters)),
    // Someone new only gets a place in the order with the next turn.
    ...shown.filter((character) => !ordered.has(character.id)).map(renderMember),
  );
  $("#combat-bar").hidden = !inCombat;
  $("#combat-round").textContent = combat ? `Round ${combat.round}` : "";
  $("#combat-next").hidden = !combatants.some((combatant) => combatant.is_active);
  $("#combat-hint").hidden = !shown.some((character) => character.condition === "dying");
  $("#combat").hidden = !inCombat && shown.length === 0;
  // A long order scrolls inside the strip.
  $("#combat-list").querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
}

/** Connect the buttons. change(path, body) sends a change and then shows the new state. */
export function setUpCombat(change) {
  send = change;
  $("#combat-next").addEventListener("click", () => send("/next"));
  $("#combat-end").addEventListener("click", () => {
    if (confirm("End the fight? The turn order and the enemies are forgotten.")) send("/end");
  });
}
