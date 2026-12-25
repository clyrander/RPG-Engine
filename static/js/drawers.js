/** The drawer with the party, the inventory, the journal, the people and the map. It sits
 *  beside the story on wide screens and slides over it on small ones. */

import { api, handleSubmit, runAction, showMessage } from "./api.js";
import { setUpCharacters, showCharacters } from "./characters.js";
import { actions, button, element } from "./dom.js";
import { openJournal, setUpJournal, showLatestEntry } from "./journal.js";
import { setUpQuests, showQuests } from "./quests.js";
import { setUpPeople, showPeople } from "./relationships.js";
import { loadSummary, setUpSummary } from "./summary.js";
import { openWorld, refreshWorld, setUpWorld } from "./world.js";

const $ = (selector) => document.querySelector(selector);
const drawer = $("#drawer");
const error = $("#drawer-error");
const itemForm = $("#item-form");

const VIEWS = ["party", "inventory", "journal", "quests", "people", "map", "realms"];
// Each button opens the first of its views and closes the drawer from any of them.
const BUTTONS = [
  [$("#party-button"), ["party"]],
  [$("#inventory-button"), ["inventory"]],
  [$("#journal-button"), ["journal", "quests", "people"]],
  [$("#map-button"), ["map", "realms"]],
];
const MAX_QUANTITY = 1_000_000;
const wide = matchMedia("(min-width: 64rem)");

let url = "";
let onChange = () => {};
let view = "inventory";

// --- Opening and closing ----------------------------------------------------

const isShowing = (name) => drawer.open && view === name;

function updateButtons() {
  for (const [opener, views] of BUTTONS) {
    opener.setAttribute("aria-expanded", views.some(isShowing));
  }
  $("#journal-tab").setAttribute("aria-pressed", view === "journal");
  $("#quests-tab").setAttribute("aria-pressed", view === "quests");
  $("#people-tab").setAttribute("aria-pressed", view === "people");
  $("#map-tab").setAttribute("aria-pressed", view === "map");
  $("#realms-tab").setAttribute("aria-pressed", view === "realms");
}

function show(name) {
  view = name;
  for (const item of VIEWS) $(`#${item}-view`).hidden = item !== name;
  $("#party-title").hidden = name !== "party";
  $("#inventory-title").hidden = name !== "inventory";
  $("#journal-tabs").hidden = !["journal", "quests", "people"].includes(name);
  $("#world-tabs").hidden = name !== "map" && name !== "realms";
  showMessage(error, "");
  if (!drawer.open) {
    if (wide.matches) drawer.show();
    else drawer.showModal();
  }
  updateButtons();
  if (name === "journal") {
    openJournal();
    runAction(error, loadSummary);
  }
  if (name === "map" || name === "realms") openWorld();
}

/** Close the drawer if it covers the story, as on phones. */
export function closeDrawerOverStory() {
  if (drawer.matches(":modal")) drawer.close();
}

function setUpOpening() {
  for (const [opener, views] of BUTTONS) {
    opener.addEventListener("click", () =>
      views.some(isShowing) ? drawer.close() : show(views[0]),
    );
  }
  $("#journal-tab").addEventListener("click", () => show("journal"));
  $("#quests-tab").addEventListener("click", () => show("quests"));
  $("#people-tab").addEventListener("click", () => show("people"));
  $("#map-tab").addEventListener("click", () => show("map"));
  $("#realms-tab").addEventListener("click", () => show("realms"));
  $("#drawer-close").addEventListener("click", () => drawer.close());
  drawer.addEventListener("close", updateButtons);

  // The browser handles Escape only when the drawer covers the story.
  drawer.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !event.isComposing && !drawer.matches(":modal")) drawer.close();
  });

  // Clicking the backdrop closes it, but not when a text selection merely ends there.
  let pressedBackdrop = false;
  drawer.addEventListener("pointerdown", (event) => {
    pressedBackdrop = event.target === drawer;
  });
  drawer.addEventListener("click", (event) => {
    if (pressedBackdrop && event.target === drawer && drawer.matches(":modal")) drawer.close();
  });

  wide.addEventListener("change", () => {
    if (!drawer.open) return;
    drawer.close();
    show(view);
  });
}

// --- Inventory --------------------------------------------------------------

let editingItem = null;

function openItemForm(item = null) {
  editingItem = item;
  itemForm.reset();
  showMessage(error, "");
  const { name, quantity, note } = itemForm.elements;
  // Stacks can grow beyond what may be typed, and must not block editing the note.
  quantity.max = Math.max(MAX_QUANTITY, item?.quantity ?? 0);
  if (item) {
    name.value = item.name;
    quantity.value = item.quantity;
    note.value = item.note;
  }
  $("#item-save").textContent = item ? "Save" : "Add";
  itemForm.hidden = false;
  name.focus();
}

function closeItemForm() {
  editingItem = null;
  itemForm.hidden = true;
}

function deleteItem(item) {
  if (!confirm(`Remove "${item.name}" from the inventory?`)) return;
  runAction(error, async () => {
    await api("DELETE", `${url}/items/${item.id}`);
    if (editingItem?.id === item.id) closeItemForm();
    onChange();
  });
}

async function saveItem(values) {
  const item = editingItem;
  values.quantity = Number(values.quantity);
  if (item) {
    // Send only what was edited, as a turn may have changed the rest meanwhile.
    const changed = Object.entries(values).filter(([name, value]) => value !== item[name]);
    if (changed.length > 0) {
      await api("PATCH", `${url}/items/${item.id}`, Object.fromEntries(changed));
    }
  } else {
    await api("POST", `${url}/items`, values);
  }
  if (editingItem === item) closeItemForm();
  onChange();
}

function renderItem(item) {
  const row = element("li", "entry");
  const title = element("p", "entry-title", item.name);
  title.append(element("span", "entry-count", `× ${item.quantity}`));
  row.append(title);
  if (item.note) row.append(element("p", "entry-text", item.note));
  row.append(
    actions(
      button("Edit", `Edit ${item.name}`, () => openItemForm(item)),
      button("Remove", `Remove ${item.name}`, () => deleteItem(item), "danger"),
    ),
  );
  return row;
}

// --- Page -------------------------------------------------------------------

/** Show new state from the server. Open forms are left alone. */
export function showDrawerState(state) {
  showCharacters(state.characters);
  $("#item-list").replaceChildren(...state.items.map(renderItem));
  $("#inventory-empty").hidden = state.items.length > 0;
  showQuests(state.quests);
  showPeople(state);
  showLatestEntry(state.latest_journal_id);
  refreshWorld();
  for (const [opener] of BUTTONS) opener.disabled = false;
}

/** Connect the drawer. onChange runs after an edit to the party, the inventory,
 *  the people or the map, and showTurn scrolls to a turn, returning false if it is not on the page. */
export function setUpDrawers(campaignUrl, options) {
  url = campaignUrl;
  onChange = options.onChange;
  setUpOpening();
  $("#item-add").addEventListener("click", () => openItemForm());
  $("#item-cancel").addEventListener("click", closeItemForm);
  handleSubmit(itemForm, error, saveItem);
  setUpCharacters(campaignUrl, onChange);
  setUpQuests(campaignUrl, onChange);
  setUpSummary(campaignUrl);
  setUpPeople(campaignUrl, onChange);
  setUpWorld(campaignUrl, {
    isShowing: () => isShowing("map") || isShowing("realms"),
    onChange,
  });

  setUpJournal(campaignUrl, {
    isShowing: () => isShowing("journal"),
    showTurn(turnId) {
      const found = options.showTurn(turnId);
      if (found) closeDrawerOverStory();
      return found;
    },
  });
}
