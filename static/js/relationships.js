/** The people in the drawer: who has been met, what they feel and what they remember. */

import { api, handleSubmit, runAction, showMessage } from "./api.js";
import { actions, button, element } from "./dom.js";

const $ = (selector) => document.querySelector(selector);
const error = $("#drawer-error");
const form = $("#relationship-form");
const memoryForm = $("#memory-form");

let url = "";
let onChange = () => {};
let editing = null; // the relationship in the form, or null for a new one
let remembering = null; // the relationship that gets a new memory

const signed = (number) => (number > 0 ? `+${number}` : `${number}`);
const towards = (relationship) => relationship.toward ?? "the party";
const describe = (relationship) => `${relationship.name} toward ${towards(relationship)}`;

// --- Forms ------------------------------------------------------------------

function closeForm() {
  editing = null;
  form.hidden = true;
}

function closeMemoryForm() {
  remembering = null;
  memoryForm.hidden = true;
}

function openForm(relationship = null) {
  closeMemoryForm();
  editing = relationship;
  form.reset();
  showMessage(error, "");
  const { name, toward, score } = form.elements;
  // Who it is about cannot be changed, only the score.
  name.disabled = toward.disabled = Boolean(relationship);
  if (relationship) {
    name.value = relationship.name;
    toward.value = relationship.toward ?? "party";
    score.value = relationship.score;
  }
  $("#relationship-save").textContent = relationship ? "Save" : "Add";
  form.hidden = false;
  (relationship ? score : name).focus();
}

function openMemoryForm(relationship) {
  closeForm();
  remembering = relationship;
  memoryForm.reset();
  showMessage(error, "");
  $("#memory-owner").textContent = `A memory of ${describe(relationship)}`;
  memoryForm.hidden = false;
  memoryForm.elements.text.focus();
}

async function save(values) {
  const relationship = editing;
  const score = Number(values.score);
  if (!relationship) {
    await api("POST", `${url}/relationships`, { ...values, score });
  } else if (score !== relationship.score) {
    // Saving an unchanged score would make a passing mood permanent.
    await api("PATCH", `${url}/relationships/${relationship.id}`, { score });
  }
  if (editing === relationship) closeForm();
  onChange();
}

async function saveMemory(values) {
  const relationship = remembering;
  await api("POST", `${url}/relationships/${relationship.id}/events`, values);
  if (remembering === relationship) closeMemoryForm();
  onChange();
}

function deleteRelationship(relationship) {
  if (!confirm(`Delete the relationship ${describe(relationship)}, with its memories?`)) return;
  runAction(error, async () => {
    await api("DELETE", `${url}/relationships/${relationship.id}`);
    if (editing?.id === relationship.id) closeForm();
    if (remembering?.id === relationship.id) closeMemoryForm();
    onChange();
  });
}

function deleteMemory(relationship, event) {
  if (!confirm(`Delete the memory "${event.text}"? The score stays the same.`)) return;
  runAction(error, async () => {
    await api("DELETE", `${url}/relationships/${relationship.id}/events/${event.id}`);
    onChange();
  });
}

// --- The list ---------------------------------------------------------------

function renderMemory(relationship, event) {
  const row = element("li", "memory");
  const text = element("p", "entry-text", event.text);
  const kind = event.kind === "major" ? "Lasting" : "Recent";
  text.prepend(element("span", `memory-kind memory-${event.kind}`, kind));
  const forget = () => deleteMemory(relationship, event);
  row.append(text, actions(button("Forget", `Delete the memory ${event.text}`, forget)));
  return row;
}

function renderRelationship(relationship) {
  const { score, bond, mood, label, events } = relationship;
  const node = element("div", "relationship");
  const title = element("p", "relationship-title", `Toward ${towards(relationship)}`);
  const count = element("span", "entry-count", `${label} ${signed(score)}`);
  count.classList.toggle("liked", score > 0);
  count.classList.toggle("disliked", score < 0);
  count.title = "From -10 (hostile) to +10 (allied)";
  title.append(count);
  node.append(title);
  if (mood !== 0) {
    const parts = `Lasting ${signed(bond)}, passing mood ${signed(mood)}`;
    node.append(element("p", "muted small", parts));
  }
  if (events.length > 0) {
    const list = element("ul", "memories");
    list.append(...events.map((event) => renderMemory(relationship, event)));
    node.append(list);
  }
  const who = describe(relationship);
  node.append(
    actions(
      button("Change", `Change ${who}`, () => openForm(relationship)),
      button("Add memory", `Add a memory to ${who}`, () => openMemoryForm(relationship)),
      button("Delete", `Delete ${who}`, () => deleteRelationship(relationship), "danger"),
    ),
  );
  return node;
}

function renderPerson({ name, note, relationships }) {
  const row = element("li", "entry");
  row.append(element("p", "entry-title", name));
  if (note) row.append(element("p", "entry-text", note));
  row.append(...relationships.map(renderRelationship));
  return row;
}

/** Show the people met and everyone with feelings. Open forms are left alone. */
export function showPeople(state) {
  const people = new Map();
  for (const npc of state.npcs) people.set(npc.name_key, { ...npc, relationships: [] });
  for (const relationship of state.relationships) {
    const { name, name_key: key } = relationship;
    if (!people.has(key)) people.set(key, { name, note: "", relationships: [] });
    people.get(key).relationships.push(relationship);
  }
  $("#people-list").replaceChildren(...[...people.values()].map(renderPerson));
  $("#people-empty").hidden = people.size > 0;
}

/** Connect the people. changed runs after an edit has been saved. */
export function setUpPeople(campaignUrl, changed) {
  url = campaignUrl;
  onChange = changed;
  $("#relationship-add").addEventListener("click", () => openForm());
  $("#relationship-cancel").addEventListener("click", closeForm);
  $("#memory-cancel").addEventListener("click", closeMemoryForm);
  handleSubmit(form, error, save);
  handleSubmit(memoryForm, error, saveMemory);
}
