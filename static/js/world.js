/** The world in the drawer: the map with its places, and the realms with their rumors. */

import { api, handleSubmit, runAction, showMessage } from "./api.js";
import { actions, button, element } from "./dom.js";
import { fitMap, hexShape, keyOf, middle, svg } from "./hexmap.js";

const $ = (selector) => document.querySelector(selector);
const error = $("#drawer-error");
const map = $("#world-map");
const scroller = $("#map-scroll");
const placeForm = $("#place-form");
const realmForm = $("#realm-form");
const setupForm = $("#world-setup");
const run = (action) => runAction(error, action);

const MARKS = {
  town: "■", village: "▪", harbor: "⚓\uFE0E", castle: "♜", tower: "♖",
  temple: "✚", ruin: "∩", cave: "◖", camp: "▲", other: "●",
};

let url = "";
let isShowing = () => false;
let onChange = () => {};
let world = null; // the latest answer from the server
let requests = 0;
let selected = null; // the hex whose details are shown
let editing = null; // the place in the form, or null for a new one
let editingRealm = null;
let shownPosition = ""; // where the party was when the map was last scrolled to it

const capitalize = (text) => text[0].toUpperCase() + text.slice(1);

function away({ distance, direction }) {
  if (distance === 0) return "Here";
  return `${distance} ${distance === 1 ? "hex" : "hexes"} ${direction}`;
}

// --- The map ----------------------------------------------------------------

function drawHex(hex, places) {
  const [x, y] = middle(hex);
  const here = keyOf(hex) === keyOf(world.map.position);
  const names = places.map((place) => place.name).join(", ");
  const label = [capitalize(hex.terrain), names, here && "the party is here"];
  const node = svg("g", { "data-key": keyOf(hex), class: "hex" });
  node.classList.toggle("hex-seen", !hex.visited);
  node.append(svg("title", {}, label.filter(Boolean).join(" · ")));
  node.append(hexShape(hex, { "data-terrain": hex.terrain }));
  if (places.length > 0) {
    node.append(svg("text", { x, y: y + 5, class: "hex-mark" }, MARKS[places[0].kind]));
  }
  if (here) node.append(hexShape(hex, { class: "hex-party" }, 3));
  return node;
}

function drawMap() {
  const { hexes, landmarks, position } = world.map;
  const places = new Map();
  for (const place of landmarks) {
    places.set(keyOf(place), [...(places.get(keyOf(place)) ?? []), place]);
  }
  // Places heard of beyond the known hexes are only in the list.
  map.replaceChildren(...hexes.map((hex) => drawHex(hex, places.get(keyOf(hex)) ?? [])));
  const { left, top } = fitMap(map, hexes);

  selected ??= position;
  // While hidden, the map has no size and cannot be scrolled.
  if (scroller.clientWidth > 0 && keyOf(position) !== shownPosition) {
    shownPosition = keyOf(position);
    const [x, y] = middle(position);
    scroller.scrollLeft = x - left - scroller.clientWidth / 2;
    scroller.scrollTop = y - top - scroller.clientHeight / 2;
    selected = position;
  }
}

function select(hex) {
  selected = hex;
  renderHex();
}

/** What is known about the selected hex. */
function renderHex() {
  const { hexes, landmarks, realms, position } = world.map;
  const hex = hexes.find((item) => keyOf(item) === keyOf(selected));
  for (const node of map.children) {
    node.classList.toggle("hex-selected", node.dataset.key === keyOf(selected));
  }
  const details = $("#hex-details");
  details.hidden = !hex;
  if (!hex) return;
  const realm = realms.find((item) => item.id === hex.realm_id);
  const title = element("p", "entry-title", capitalize(hex.terrain));
  title.append(element("span", "entry-count", `(${hex.q}, ${hex.r})`));
  const facts = [realm?.name, hex.visited ? "Visited" : "Seen from afar"];
  const names = landmarks.filter((item) => keyOf(item) === keyOf(hex)).map((item) => item.name);
  details.replaceChildren(title, element("p", "muted small", facts.filter(Boolean).join(" · ")));
  if (names.length > 0) details.append(element("p", "entry-text", names.join(", ")));
  const row = actions(button("Add place", "Add a place in this hex", () => openPlaceForm()));
  if (keyOf(hex) !== keyOf(position)) {
    row.append(button("Move party here", "Move the party to this hex", () => moveParty(hex)));
  }
  details.append(row);
}

// --- Places -----------------------------------------------------------------

function closePlaceForm() {
  editing = null;
  placeForm.hidden = true;
}

function openPlaceForm(place = null) {
  editing = place;
  placeForm.reset();
  showMessage(error, "");
  const { name, kind, note } = placeForm.elements;
  if (place) {
    name.value = place.name;
    kind.value = place.kind;
    note.value = place.note;
  }
  const hex = place ?? selected;
  placeForm.dataset.q = hex.q;
  placeForm.dataset.r = hex.r;
  $("#place-title").textContent = place ? `Edit ${place.name}` : `New place in (${hex.q}, ${hex.r})`;
  placeForm.hidden = false;
  placeForm.scrollIntoView({ block: "nearest" });
  name.focus();
}

async function savePlace(values) {
  const place = editing;
  if (place) {
    // Send only what was edited, as a turn may have changed the rest meanwhile.
    const changed = Object.entries(values).filter(([name, value]) => value !== place[name]);
    if (changed.length > 0) {
      const body = Object.fromEntries(changed);
      await api("PATCH", `${url}/world/landmarks/${place.id}`, body);
    }
  } else {
    const { q, r } = placeForm.dataset;
    const body = { ...values, q: Number(q), r: Number(r) };
    await api("POST", `${url}/world/landmarks`, body);
  }
  if (editing === place) closePlaceForm();
  onChange();
}

function deletePlace(place) {
  if (!confirm(`Delete "${place.name}" from the map?`)) return;
  run(async () => {
    await api("DELETE", `${url}/world/landmarks/${place.id}`);
    if (editing?.id === place.id) closePlaceForm();
    onChange();
  });
}

function moveParty({ q, r }) {
  if (!confirm("Move the party here? It takes no time in the story.")) return;
  run(async () => {
    await api("POST", `${url}/world/position`, { q, r });
    onChange();
  });
}

function renderPlace(place) {
  const row = element("li", "entry");
  const title = element("p", "entry-title", place.name);
  title.append(element("span", "entry-count", away(place)));
  row.append(title, element("p", "muted small", capitalize(place.kind)));
  if (place.note) row.append(element("p", "entry-text", place.note));
  const known = world.map.hexes.some((hex) => keyOf(hex) === keyOf(place));
  const show = () => {
    select(place);
    map.querySelector(".hex-selected")?.scrollIntoView({ block: "center", inline: "center" });
  };
  const buttons = actions(button("Edit", `Edit ${place.name}`, () => openPlaceForm(place)));
  if (known) buttons.prepend(button("Show", `Show ${place.name} on the map`, show));
  if (place.source !== "generated") {
    buttons.append(button("Delete", `Delete ${place.name}`, () => deletePlace(place), "danger"));
  }
  row.append(buttons);
  return row;
}

// --- Realms and rumors ------------------------------------------------------

function closeRealmForm() {
  editingRealm = null;
  realmForm.hidden = true;
}

function openRealmForm(realm) {
  editingRealm = realm;
  realmForm.reset();
  showMessage(error, "");
  realmForm.elements.name.value = realm.name;
  realmForm.elements.note.value = realm.note;
  realmForm.hidden = false;
  realmForm.scrollIntoView({ block: "nearest" });
  realmForm.elements.name.focus();
}

async function saveRealm(values) {
  const realm = editingRealm;
  const changed = Object.entries(values).filter(([name, value]) => value !== realm[name]);
  if (changed.length > 0) {
    await api("PATCH", `${url}/world/realms/${realm.id}`, Object.fromEntries(changed));
  }
  if (editingRealm === realm) closeRealmForm();
  onChange();
}

function renderRealm(realm) {
  const row = element("li", "entry");
  const title = element("p", "entry-title", realm.name);
  if (realm.id === world.map.realm_id) title.append(element("span", "entry-count", "Here"));
  row.append(title, element("p", "muted small", capitalize(realm.kind)));
  if (realm.note) row.append(element("p", "entry-text", realm.note));
  if (realm.relations.length > 0) {
    const list = element("ul", "relations small");
    for (const { name, attitude } of realm.relations) {
      const item = element("li", "", `${name}: `);
      const mood = element("span", "entry-count", attitude);
      mood.classList.toggle("liked", attitude === "Allied" || attitude === "Friendly");
      mood.classList.toggle("disliked", attitude === "Hostile" || attitude === "At war");
      item.append(mood);
      list.append(item);
    }
    row.append(list);
  }
  row.append(actions(button("Edit", `Edit ${realm.name}`, () => openRealmForm(realm))));
  return row;
}

function renderRumor(rumor) {
  const row = element("li", "entry");
  const days = rumor.days_ago;
  const when = days === 0 ? "Today" : days === 1 ? "Yesterday" : `${days} days ago`;
  row.append(element("p", "entry-text", rumor.text));
  row.append(element("p", "muted small", `${when} · ${away(rumor)}`));
  return row;
}

// --- The whole view ---------------------------------------------------------

function render() {
  const shown = world.map;
  $("#world-off").hidden = Boolean(shown);
  $("#map-content").hidden = !shown;
  $("#realms-content").hidden = !shown;
  $("#realms-off").hidden = Boolean(shown);
  $("#world-on").hidden = !world.is_set_up;
  setupForm.hidden = world.is_set_up;
  if (!shown) {
    shownPosition = "";
    return;
  }
  const { time, weather, terrain } = shown;
  $("#world-now").textContent = `${time} · ${capitalize(weather)} · ${capitalize(terrain)}`;
  drawMap();
  renderHex();
  $("#place-list").replaceChildren(...shown.landmarks.map(renderPlace));
  $("#realm-list").replaceChildren(...shown.realms.map(renderRealm));
  $("#rumor-list").replaceChildren(...shown.rumors.map(renderRumor));
  $("#rumor-empty").hidden = shown.rumors.length > 0;
}

/** Fetch and show the world. Only the newest request counts. */
async function load() {
  const request = ++requests;
  const answer = await api("GET", `${url}/world`);
  if (request !== requests) return;
  world = answer;
  render();
}

/** Load the world and scroll the map to the party. */
export function openWorld() {
  shownPosition = "";
  return run(load);
}

/** The state has changed, so the map may have as well. It is only fetched while shown. */
export function refreshWorld() {
  if (isShowing()) run(load);
}

function setEnabled(enabled) {
  run(async () => {
    await api("PATCH", `${url}/world`, { enabled });
    closePlaceForm();
    closeRealmForm();
    onChange();
  });
}

/** Connect the world. isShowing tells whether one of its views is open, and changed runs
 *  after an edit has been saved. */
export function setUpWorld(campaignUrl, options) {
  url = campaignUrl;
  isShowing = options.isShowing;
  onChange = options.onChange;
  map.addEventListener("click", (event) => {
    const key = event.target.closest("[data-key]")?.dataset.key;
    const hex = world.map.hexes.find((item) => keyOf(item) === key);
    if (hex) select(hex);
  });
  $("#place-cancel").addEventListener("click", closePlaceForm);
  $("#realm-cancel").addEventListener("click", closeRealmForm);
  $("#world-on").addEventListener("click", () => setEnabled(true));
  $("#world-turn-off").addEventListener("click", () => setEnabled(false));
  handleSubmit(placeForm, error, savePlace);
  handleSubmit(realmForm, error, saveRealm);
  handleSubmit(setupForm, error, async ({ terrain }) => {
    await api("POST", `${url}/world`, { terrain: terrain || null });
    onChange();
  });
}
