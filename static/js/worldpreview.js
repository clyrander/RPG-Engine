/** Choosing the world of a new campaign: its starting terrain, its seed and a preview. */

import { api, showMessage } from "./api.js";
import { describeHidden, describeIssues } from "./blueprintissues.js";
import { element } from "./dom.js";
import { getDraft } from "./draft.js";
import { byHex, fitMap, hexShape, keyOf, placeMark, svg } from "./hexmap.js";

const $ = (selector) => document.querySelector(selector);
const terrain = $("#start-terrain");
const seed = $("#seed");
const map = $("#world-preview");
const summary = $("#preview-text");
const placeText = $("#preview-places");
const warningList = $("#preview-warnings");
const hiddenNote = $("#preview-hidden");
const error = $("#world-error");

let shown = null; // the preview that matches the fields, if there is one
let shownFor = null; // what the draft had on the map then
let requests = 0;
let typed = false; // whether the player chose the seed, so that it must be kept

const hasWorld = () => terrain.value !== "none";
const capitalize = (text) => text[0].toUpperCase() + text.slice(1);

/** All in the draft that decides where places are. Without any on the map it is empty, so that
 *  other edits never replace a world the player likes. */
function placesInDraft() {
  const { locations, start } = getDraft();
  if (!locations.some((item) => item.map)) return "";
  const parts = locations.map((it) => [it.name, it.type, it.parent, it.known, it.map]);
  return JSON.stringify([start.location, parts]);
}

/** The seed the player typed, or null if it is not one. */
function typedSeed() {
  const text = seed.value.trim();
  return /^\d{1,16}$/.test(text) && Number.isSafeInteger(Number(text)) ? Number(text) : null;
}

function drawPlaces({ hexes, places }) {
  const drawn = new Set(hexes.map(keyOf));
  const listed = (title, items) =>
    items.length ? [`${title}: ${items.map(({ name }) => name).join(", ")}.`] : [];
  placeText.textContent = [
    ...listed("On the map", places.filter((place) => drawn.has(keyOf(place)))),
    ...listed("Further away", places.filter((place) => !drawn.has(keyOf(place)))),
  ].join(" ");
}

/** Show the warnings, apart from those that would tell something hidden. */
function drawWarnings(warnings) {
  const { texts, hidden } = describeIssues(warnings);
  warningList.replaceChildren(...texts.map((text) => element("li", "warning", text)));
  warningList.hidden = texts.length === 0;
  showMessage(hiddenNote, describeHidden(0, hidden));
}

function draw({ hexes, position, terrain: start, places }) {
  const placed = byHex(places);
  map.replaceChildren(
    ...hexes.map((hex) => {
      const node = svg("g", { class: "hex" });
      const here = placed.get(keyOf(hex)) ?? [];
      const names = here.map(({ name }) => name).join(", ");
      node.append(svg("title", {}, [capitalize(hex.terrain), names].filter(Boolean).join(" · ")));
      node.append(hexShape(hex, { "data-terrain": hex.terrain }));
      if (here.length > 0) node.append(placeMark(hex, here[0].kind));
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
  placeText.textContent = "";
  drawWarnings([]);
  const draft = getDraft();
  const places = placesInDraft();
  try {
    // Never replaced by a random one, which the player did not ask for.
    if (typed && typedSeed() === null) {
      throw new Error(`The seed must be a whole number from 0 to ${Number.MAX_SAFE_INTEGER}.`);
    }
    const start = { ...draft.start, ...choices() };
    const answer = await api("POST", "/api/blueprints/map", { ...draft, start });
    if (request !== requests) return false;
    shown = answer;
    shownFor = places;
  } catch (problem) {
    if (request !== requests) return false;
    map.replaceChildren();
    summary.textContent = "";
    // Its message lists the problems, which may be secret.
    if (problem.code === "invalid_blueprint" || problem.code === "validation_error") {
      throw new Error("The campaign has errors. Go back to Review and press Check.");
    }
    throw problem;
  }
  seed.value = shown.seed;
  draw(shown);
  drawPlaces(shown);
  drawWarnings(shown.warnings);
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

/** Show a preview, unless there is one already that fits the draft. */
export function openPreview() {
  if (!shown || shownFor !== placesInDraft()) refresh();
  // Spoilers may have been turned on or off since.
  else drawWarnings(shown.warnings);
}

/** Fill in the choices of a blueprint. */
export function loadWorld(start) {
  terrain.value = start.world ? (start.terrain ?? "") : "none";
  seed.value = start.seed ?? "";
  typed = start.seed !== null;
  requests += 1;
  shown = null;
}

/** The choices as the blueprint keeps them. A seed is only kept if the player typed it, so
 *  that a shared file does not tie everyone to one that was drawn at random. */
function choices() {
  if (!hasWorld()) return { world: false };
  return { world: true, terrain: terrain.value || null, seed: typed ? typedSeed() : null };
}

/** The world to create, or null if the choices changed while being checked. */
export async function readWorld() {
  if (!hasWorld()) return { world: false, terrain: null, seed: null };
  if (!shown && !(await load())) return null;
  return { world: true, terrain: terrain.value || null, seed: shown.seed };
}

/** Connect the fields. onChange gets the choices whenever the player changes them. */
export function setUpPreview(onChange) {
  terrain.addEventListener("change", () => {
    onChange(choices());
    refresh();
  });
  seed.addEventListener("input", () => {
    typed = seed.value.trim() !== "";
    requests += 1; // an answer on its way must not replace what is being typed
    shown = null;
    onChange(choices());
  });
  seed.addEventListener("change", refresh);
  $("#reroll").addEventListener("click", () => {
    typed = false;
    onChange(choices());
    refresh();
  });
}
