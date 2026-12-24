/** The journal in the drawer: entries by the Dungeon Master and the player's own notes. */

import { api, handleSubmit, runAction, showMessage } from "./api.js";
import { actions, button, element } from "./dom.js";

const $ = (selector) => document.querySelector(selector);
const error = $("#drawer-error");
const form = $("#note-form");
const text = form.elements.text;
const list = $("#journal-list");
const older = $("#journal-older");
const run = (action) => runAction(error, action);

let url = "";
let isShowing = () => false;
let showTurn = () => {};

let entries = []; // newest first
let hasOlder = false;
let requests = 0;
let latestId = 0; // newest entry by the Dungeon Master

// --- News -------------------------------------------------------------------

const seenKey = () => `journal-seen:${url}`;
const seenId = () => Number(localStorage.getItem(seenKey()));

function updateNews() {
  const news = latestId > seenId();
  $("#journal-button").setAttribute("aria-label", news ? "Journal, new entry" : "Journal");
  for (const node of [$("#journal-button"), $("#journal-tab")]) {
    node.classList.toggle("has-news", news);
  }
}

function markSeen(id) {
  localStorage.setItem(seenKey(), id);
  updateNews();
}

/** Tell the journal which entry by the Dungeon Master is the newest. */
export function showLatestEntry(id) {
  const changed = (id ?? 0) !== latestId;
  latestId = id ?? 0;
  // Ids are reused after an undo, or if a deleted campaign's address is used again.
  if (latestId < seenId()) markSeen(latestId);
  updateNews();
  if (changed && isShowing()) openJournal();
}

// --- Entries ----------------------------------------------------------------

function goToTurn(entry) {
  const found = showTurn(entry.turn_id);
  showMessage(error, found ? "" : "That turn is further back. Load it with “Show earlier turns”.");
}

function renderEntry(entry) {
  const row = element("li", "entry");
  const time = element("time", "", new Date(entry.created_at).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }));
  time.dateTime = entry.created_at;
  const heading = element("p", "muted small", entry.is_player_note ? "Your note · " : "");
  heading.append(time);
  row.append(heading, element("p", "entry-text", entry.text));
  row.append(
    entry.is_player_note
      ? actions(
          button("Edit", "Edit this note", () => startEditing(entry)),
          button("Delete", "Delete this note", () => deleteNote(entry), "danger"),
        )
      : actions(button("Show turn", "Show the turn this is from", () => goToTurn(entry))),
  );
  return row;
}

function render() {
  list.replaceChildren(...entries.map(renderEntry));
  $("#journal-empty").hidden = entries.length > 0;
  older.hidden = !hasOlder;
}

/** Fetch the newest entries, keeping older ones that were already loaded. */
async function load() {
  const request = ++requests;
  const latest = latestId;
  const page = await api("GET", `${url}/journal`);
  if (request !== requests) return;
  const last = page.entries.at(-1)?.id ?? 0;
  // Without an overlap there may be a gap, so the older entries are dropped.
  const overlaps = page.has_more && entries.some((entry) => entry.id >= last);
  const kept = overlaps ? entries.filter((entry) => entry.id < last) : [];
  if (kept.length === 0) hasOlder = page.has_more;
  entries = [...page.entries, ...kept];
  render();
  if (isShowing()) markSeen(latest);
}

export function openJournal() {
  return run(load);
}

/** Show the entry of a turn that replaced another. SQLite reuses the ids of deleted
 *  entries, so it can look like one that was already shown and seen. */
export async function showReplacedEntry(turnId) {
  if (isShowing()) return openJournal();
  const page = await api("GET", `${url}/journal`);
  const entry = page.entries.find((item) => item.turn_id === turnId);
  if (entry && entry.id <= seenId() && !isShowing()) markSeen(entry.id - 1);
}

async function loadOlder() {
  const before = entries.at(-1).id;
  older.disabled = true;
  try {
    const page = await api("GET", `${url}/journal?before=${before}`);
    if (entries.at(-1)?.id !== before) return; // reloaded meanwhile
    entries.push(...page.entries);
    hasOlder = page.has_more;
    render();
  } finally {
    older.disabled = false;
  }
}

// --- Notes ------------------------------------------------------------------

let editing = null;
let draft = ""; // an unsaved new note, put aside while another is edited

function startEditing(entry) {
  if (!editing) draft = text.value;
  editing = entry;
  text.value = entry.text;
  $("#note-save").textContent = "Save";
  $("#note-cancel").hidden = false;
  text.focus();
}

function stopEditing() {
  editing = null;
  text.value = draft;
  draft = "";
  $("#note-save").textContent = "Add note";
  $("#note-cancel").hidden = true;
}

function deleteNote(entry) {
  if (!confirm("Delete this note?")) return;
  run(async () => {
    await api("DELETE", `${url}/journal/${entry.id}`);
    entries = entries.filter((item) => item.id !== entry.id);
    if (editing?.id === entry.id) stopEditing();
    render();
    await load();
  });
}

export function setUpJournal(campaignUrl, options) {
  url = campaignUrl;
  ({ isShowing, showTurn } = options);
  older.addEventListener("click", () => run(loadOlder));
  $("#note-cancel").addEventListener("click", stopEditing);

  handleSubmit(form, error, async (values) => {
    const entry = editing;
    if (entry) {
      const saved = await api("PATCH", `${url}/journal/${entry.id}`, values);
      entries = entries.map((item) => (item.id === saved.id ? saved : item));
      if (editing === entry) stopEditing();
      render();
    } else {
      await api("POST", `${url}/journal`, values);
      // Keep what was typed, or put aside, while the note was being saved.
      if (editing) draft = draft === values.text ? "" : draft;
      else if (text.value === values.text) text.value = "";
    }
    await load();
  });
}
