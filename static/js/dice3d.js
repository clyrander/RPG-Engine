/** Optional 3D dice. They only show results the server has already decided, and a turn is
 *  shown without them if anything goes wrong. */

const $ = (selector) => document.querySelector(selector);
const table = $("#dice-table");
const toggle = $("#dice-toggle");

const LIBRARY = "/static/vendor/dice-box-threejs/dice-box-threejs.es.js";
const SETTING = "dice-3d"; // per device, as phones and desktops differ
const SHAPES = new Set([4, 6, 8, 10, 12, 20]);
const MAX_DICE = 12;
const MAX_WAIT_MS = 8000; // also when the tab is in the background, where nothing moves
const HOLD_MS = 1200;

let box = null;

const isOn = () => localStorage.getItem(SETTING) === "on";
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function showSetting() {
  toggle.textContent = `3D dice: ${isOn() ? "on" : "off"}`;
  toggle.setAttribute("aria-pressed", isOn());
}

/** The dice of a turn as the library wants them, such as 2d20+1d6@4,15,3. */
function notation(turn) {
  const groups = [];
  let room = MAX_DICE;
  for (const { sides, rolls } of turn.messages.flatMap((message) => message.dice ?? [])) {
    if (!SHAPES.has(sides) || rolls.length === 0 || rolls.length > room) continue;
    groups.push({ sides, rolls });
    room -= rolls.length;
  }
  if (groups.length === 0) return "";
  const dice = groups.map(({ sides, rolls }) => `${rolls.length}d${sides}`).join("+");
  return `${dice}@${groups.flatMap(({ rolls }) => rolls).join(",")}`;
}

/** Fetch the library the first time it is needed. The table must be visible, as the
 *  library measures it. */
async function openTable() {
  table.hidden = false;
  if (box) {
    // The library also measures when the window changes, such as when a phone's keyboard
    // opens. The table is hidden then and has no size.
    box.setDimensions({ x: table.clientWidth, y: table.clientHeight });
    return;
  }
  const { default: DiceBox } = await import(LIBRARY);
  const created = new DiceBox("#dice-table", {
    sounds: false,
    theme_colorset: "white",
    theme_material: "plastic",
  });
  await created.initialize();
  box = created;
}

/** Roll the dice of a turn, if the player wants that. A tap skips it. */
export async function rollDice(turn) {
  if (!isOn() || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const dice = notation(turn);
  if (!dice) return;
  const skipped = new Promise((resolve) => {
    table.addEventListener("click", resolve, { once: true });
  });
  const rolled = openTable()
    .then(() => box.roll(dice))
    .then(() => wait(HOLD_MS));
  try {
    await Promise.race([rolled, skipped, wait(MAX_WAIT_MS)]);
  } catch (error) {
    // For example without WebGL. The results are in the text anyway.
    console.warn("The 3D dice could not be shown:", error);
  } finally {
    table.hidden = true;
    rolled.catch(() => {});
    box?.clearDice();
  }
}

export function setUpDice() {
  showSetting();
  toggle.addEventListener("click", () => {
    localStorage.setItem(SETTING, isOn() ? "off" : "on");
    showSetting();
  });
}
