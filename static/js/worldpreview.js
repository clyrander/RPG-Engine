/** Choosing the world of a new campaign: its starting terrain, its seed and a preview. */

import { api, showMessage } from "./api.js";
import { fitMap, hexShape, keyOf, svg } from "./hexmap.js";

const $ = (selector) => document.querySelector(selector);
const terrain = $("#start-terrain");
const seed = $("#seed");
const map = $("#world-preview");
const summary = $("#preview-text");
const error = $("#world-error");

let shown = null; // the preview that matches the fields, if there is one
let requests = 0;
let typed = false; // whether the player chose the seed, so that it must be kept

const hasWorld = () => terrain.value !== "none";
const capitalize = (text) => text[0].toUpperCase() + text.slice(1);

function draw({ hexes, position, terrain: start }) {
  map.replaceChildren(
    ...hexes.map((hex) => {
      const node = svg("g", { class: "hex" });
      node.append(svg("title", {}, capitalize(hex.terrain)));
      node.append(hexShape(hex, { "data-terrain": hex.terrain }));
      if (keyOf(hex) === keyOf(position)) node.append(hexShape(hex, { class: "hex-party" }, 3));
      return node;
    }),
  );
  fitMap(map, hexes);
  const counts = new Map();
  for (const hex of hexes) counts.set(hex.terrain, (counts.get(hex.terrain) ?? 0) + 1);
  const common = [...counts].sort(([, a], [, b]) => b - a).map(([name]) => name);
  summary.textContent = `You start in the marked hex: ${start}. The land around it, most common first: ${common.join(", ")}.`;
}

/** Fetch and show the world of the fields. Only the newest request counts; returns whether
 *  this was it. */
async function load() {
  const request = ++requests;
  shown = null;
  map.classList.add("outdated");
  summary.textContent = "Looking for a world…";
  const query = new URLSearchParams();
  if (terrain.value) query.set("terrain", terrain.value);
  if (typed) query.set("seed", seed.value.trim());
  try {
    const answer = await api("GET", `/api/world-preview?${query}`);
    if (request !== requests) return false;
    shown = answer;
  } catch (problem) {
    if (request !== requests) return false;
    map.replaceChildren();
    summary.textContent = "";
    throw problem;
  }
  seed.value = shown.seed;
  draw(shown);
  map.classList.remove("outdated");
  return true;
}

async function refresh() {
  showMessage(error, "");
  $("#world-fields").hidden = !hasWorld();
  seed.disabled = !hasWorld();
  if (!hasWorld()) {
    requests += 1; // an answer on its way no longer matters
    shown = null;
    return;
  }
  try {
    await load();
  } catch (problem) {
    showMessage(error, problem.message);
  }
}

/** Show a preview unless there is one already. */
export function openPreview() {
  if (hasWorld() && !shown) refresh();
}

/** The choices as fields of a new campaign, or null if they changed while being checked. */
export async function readWorld() {
  if (!hasWorld()) return { world: false, start_terrain: null, seed: null };
  if (!shown && !(await load())) return null;
  return { world: true, start_terrain: terrain.value || null, seed: shown.seed };
}

export function setUpPreview() {
  terrain.addEventListener("change", refresh);
  seed.addEventListener("input", () => {
    typed = seed.value.trim() !== "";
    requests += 1; // an answer on its way must not replace what is being typed
    shown = null;
  });
  seed.addEventListener("change", refresh);
  $("#reroll").addEventListener("click", () => {
    typed = false;
    refresh();
  });
}
