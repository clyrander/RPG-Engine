/** The strip below the header: the party's hit points in combat, and death saves. */

import { element } from "./dom.js";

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

function renderMember(character) {
  const { name, class_name: className, condition, hp_current: current, hp_max: max } = character;
  const row = element("li", "combatant");
  row.dataset.class = className;
  row.append(element("span", "combatant-name", name));
  row.append(
    condition === "up" ? element("span", "", `${current}/${max} HP`) : renderCondition(character),
  );
  return row;
}

/** Show the party in combat, and otherwise only those at 0 hit points. */
export function showCombat({ in_combat: inCombat, characters }) {
  const party = characters.filter((character) => character.role !== "npc");
  const shown = inCombat ? party : party.filter((character) => character.condition !== "up");
  $("#combat-list").replaceChildren(...shown.map(renderMember));
  $("#combat-hint").hidden = !shown.some((character) => character.condition === "dying");
  $("#combat").hidden = shown.length === 0;
}
