/** The quests in the drawer: those the party is on, and those that are over. */

import { api, handleSubmit, runAction, showMessage } from "./api.js";
import { actions, button, element } from "./dom.js";

const $ = (selector) => document.querySelector(selector);
const error = $("#drawer-error");
const form = $("#quest-form");

const STATUSES = { active: "Active", completed: "Completed", failed: "Failed" };

let url = "";
let onChange = () => {};
let editing = null; // the quest in the form, or null for a new one

function closeForm() {
  editing = null;
  form.hidden = true;
}

function openForm(quest = null) {
  editing = quest;
  form.reset();
  showMessage(error, "");
  const { title, status, note } = form.elements;
  if (quest) {
    title.value = quest.title;
    status.value = quest.status;
    note.value = quest.note;
  }
  $("#quest-status").hidden = !quest;
  $("#quest-save").textContent = quest ? "Save" : "Add";
  form.hidden = false;
  title.focus();
}

async function save(values) {
  const quest = editing;
  if (quest) {
    // Send only what was edited, as a turn may have changed the rest meanwhile.
    const changed = Object.entries(values).filter(([name, value]) => value !== quest[name]);
    if (changed.length > 0) {
      await api("PATCH", `${url}/${quest.id}`, Object.fromEntries(changed));
    }
  } else {
    await api("POST", url, { title: values.title, note: values.note });
  }
  if (editing === quest) closeForm();
  onChange();
}

function deleteQuest(quest) {
  if (!confirm(`Delete the quest "${quest.title}"?`)) return;
  runAction(error, async () => {
    await api("DELETE", `${url}/${quest.id}`);
    if (editing?.id === quest.id) closeForm();
    onChange();
  });
}

function renderQuest(quest) {
  const row = element("li", `entry quest-${quest.status}`);
  const title = element("p", "entry-title", quest.title);
  title.append(element("span", "entry-count", STATUSES[quest.status]));
  row.append(title);
  if (quest.note) row.append(element("p", "entry-text", quest.note));
  row.append(
    actions(
      button("Edit", `Edit ${quest.title}`, () => openForm(quest)),
      button("Delete", `Delete ${quest.title}`, () => deleteQuest(quest), "danger"),
    ),
  );
  return row;
}

/** Show the quests from new state, those still active first. An open form is left alone. */
export function showQuests(quests) {
  const active = quests.filter((quest) => quest.status === "active");
  const over = quests.filter((quest) => quest.status !== "active").reverse();
  $("#quest-list").replaceChildren(...[...active, ...over].map(renderQuest));
  $("#quest-empty").hidden = quests.length > 0;
}

/** Connect the quests. changed runs after an edit has been saved. */
export function setUpQuests(campaignUrl, changed) {
  url = `${campaignUrl}/quests`;
  onChange = changed;
  $("#quest-add").addEventListener("click", () => openForm());
  $("#quest-cancel").addEventListener("click", closeForm);
  handleSubmit(form, error, save);
}
