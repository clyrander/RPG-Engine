/** Image prompts waiting for review: the list of them, the dialog and following those that
 *  are queued. Nothing is painted until the player queues it. */

import { api, isUnclear, runAction } from "./api.js";
import { actions, button, element } from "./dom.js";

const POLL_MS = 3000;
const $ = (selector) => document.querySelector(selector);

let campaign = "";
let hooks = {};
let drafts = new Map(); // client_turn_id -> draft
let version = 0; // of the list, so that a slow answer cannot bring back old values
let polling = false;
const edits = new Map(); // client_turn_id -> text that is typed but not saved
const cards = new Map(); // client_turn_id -> { key, node, box }

export const draftOf = (id) => drafts.get(id);

/** Replace the list. onFinished gets those that left the queue without coming back. */
function setDrafts(list) {
  version++;
  const before = drafts;
  drafts = new Map(list.map((draft) => [draft.client_turn_id, draft]));
  for (const [id, draft] of before) {
    if (draft.status === "queued" && !drafts.has(id)) hooks.onFinished(draft);
  }
  for (const [id, typed] of edits) {
    if (drafts.get(id)?.created_at !== typed.created_at) edits.delete(id);
  }
  render();
  hooks.onChange();
  poll();
}

function setDraft(draft) {
  setDrafts([...new Map(drafts).set(draft.client_turn_id, draft).values()]);
}

export async function loadDrafts() {
  const request = ++version;
  const list = await api("GET", `${campaign}/image-drafts`);
  if (request === version) setDrafts(list);
}

/** Write a prompt for a turn, or write it again. */
export async function createDraft(id, options = {}) {
  const draft = await api("POST", `${campaign}/turns/${id}/image-draft`, options);
  if (!draft) return; // nothing to draw it from without asking the Dungeon Master
  edits.delete(id);
  setDraft(draft);
}

async function poll() {
  if (polling) return;
  polling = true;
  while ([...drafts.values()].some((draft) => draft.status === "queued")) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    try {
      await loadDrafts();
    } catch (error) {
      if (error.status === 401) location.assign("/login");
      if (!isUnclear(error)) break;
    }
  }
  polling = false;
}

// --- The dialog --------------------------------------------------------------

const typed = (draft) => edits.get(draft.client_turn_id) ?? draft;

async function save(draft) {
  const text = edits.get(draft.client_turn_id);
  if (!text) return;
  const { positive_prompt, negative_prompt } = text;
  const url = `${campaign}/image-drafts/${draft.client_turn_id}`;
  const saved = await api("PATCH", url, { positive_prompt, negative_prompt });
  // Kept if more was typed meanwhile.
  if (edits.get(draft.client_turn_id) === text) edits.delete(draft.client_turn_id);
  setDraft(saved);
}

/** Run a change from the dialog with its buttons locked. */
function change(node, action) {
  node.disabled = true;
  runAction($("#drafts-error"), async () => {
    try {
      await action();
    } catch (error) {
      // It may have been painted, removed or queued elsewhere.
      await loadDrafts();
      throw error;
    } finally {
      node.disabled = false;
      updateQueueButton(); // which may have nothing left to queue
    }
  });
}

async function discard(draft) {
  await api("DELETE", `${campaign}/image-drafts/${draft.client_turn_id}`);
  edits.delete(draft.client_turn_id);
  drafts.delete(draft.client_turn_id); // not painted, so not reported as finished
  setDrafts([...drafts.values()]);
}

function badges(draft) {
  const row = element("p", "draft-badges");
  if (draft.status === "queued") row.append(element("span", "badge badge-info", "Queued"));
  if (draft.people >= 4) {
    const text = "4+ people: drafted as an atmosphere shot";
    row.append(element("span", "badge badge-info", text));
  } else if (draft.atmosphere) {
    row.append(element("span", "badge badge-info", "Atmosphere shot"));
  } else if (draft.people === 3) {
    row.append(element("span", "badge", "3 people: features may blend"));
    if (draft.status === "draft") {
      const label = "Write this prompt again as an atmosphere shot";
      const generalize = button("Make atmosphere shot", label, ({ target }) => {
        const question = "Your unsaved changes to this prompt will be lost. Continue?";
        if (edits.has(draft.client_turn_id) && !confirm(question)) return;
        change(target, () => createDraft(draft.client_turn_id, { generalize: true }));
      });
      row.append(generalize);
    }
  }
  return row;
}

function promptField(draft, name, title, rows, onInput) {
  const field = element("label", "small", title);
  const input = element("textarea", "");
  input.rows = rows;
  input.maxLength = 4000;
  input.spellcheck = false;
  input.readOnly = draft.status === "queued";
  input.value = typed(draft)[name];
  input.addEventListener("input", () => {
    const { created_at, positive_prompt, negative_prompt } = typed(draft);
    const text = { created_at, positive_prompt, negative_prompt, [name]: input.value };
    edits.set(draft.client_turn_id, text);
    onInput();
  });
  field.append(input);
  return field;
}

// The title too, as the turn of a draft may be shown only later.
const keyOf = (draft) => JSON.stringify([draft, hooks.titleOf(draft)]);

function createCard(draft) {
  const node = element("li", "entry");
  const title = hooks.titleOf(draft);
  const select = element("label", "check");
  const box = element("input", "");
  box.type = "checkbox";
  const update = () => {
    box.disabled = draft.status === "queued" || !typed(draft).positive_prompt.trim();
    if (box.disabled) box.checked = false;
    updateQueueButton();
  };
  box.addEventListener("change", updateQueueButton);
  select.append(box, element("span", "entry-title", title));

  const cancel = draft.status === "queued" ? "Cancel and discard" : "Discard";
  const drop = ({ target }) => change(target, () => discard(draft));
  const buttons = [button(cancel, `${cancel}: ${title}`, drop, "danger")];
  if (draft.status === "draft") {
    const store = ({ target }) => change(target, () => save(draft));
    buttons.unshift(button("Save", `Save: ${title}`, store));
  }

  node.append(select, badges(draft));
  if (draft.note) node.append(element("p", "warning small", draft.note));
  node.append(
    promptField(draft, "positive_prompt", "Prompt", 5, update),
    promptField(draft, "negative_prompt", "Negative prompt", 2, update),
    actions(...buttons),
  );
  box.disabled = draft.status === "queued" || !typed(draft).positive_prompt.trim();
  return { key: keyOf(draft), node, box };
}

const selected = () => [...cards].filter(([, card]) => card.box.checked).map(([id]) => id);

function updateQueueButton() {
  const number = selected().length;
  $("#drafts-queue").disabled = number === 0;
  $("#drafts-queue").textContent = number ? `Queue selected (${number})` : "Queue selected";
}

/** Only changed cards are made again, so that typing is not interrupted. */
function render() {
  const list = $("#drafts-list");
  for (const [id, card] of cards) {
    if (drafts.has(id)) continue;
    card.node.remove();
    cards.delete(id);
  }
  const ordered = [...drafts.values()].sort((a, b) => a.turn_id - b.turn_id);
  ordered.forEach((draft, index) => {
    let card = cards.get(draft.client_turn_id);
    if (card?.key !== keyOf(draft)) {
      const next = createCard(draft);
      next.box.checked = Boolean(card?.box.checked) && !next.box.disabled;
      card?.node.replaceWith(next.node);
      cards.set(draft.client_turn_id, next);
      card = next;
    }
    if (list.children[index] !== card.node) {
      list.insertBefore(card.node, list.children[index] ?? null);
    }
  });
  $("#drafts-empty").hidden = drafts.size > 0;
  $("#drafts-button").hidden = drafts.size === 0;
  $("#drafts-button").textContent = `Image prompts (${drafts.size})`;
  updateQueueButton();
}

/** Show the dialog, at the draft of one turn if given. */
export function openReview(id) {
  render();
  if (!$("#drafts-dialog").open) $("#drafts-dialog").showModal();
  cards.get(id)?.node.scrollIntoView({ block: "start" });
}

async function queueSelected() {
  const ids = selected();
  // What is painted is what is shown, saved or not.
  for (const id of ids) await save(drafts.get(id));
  const url = `${campaign}/image-drafts/queue`;
  const queued = await api("POST", url, { client_turn_ids: ids });
  for (const draft of queued) drafts = new Map(drafts).set(draft.client_turn_id, draft);
  setDrafts([...drafts.values()]);
}

/** titleOf names a draft's turn. onChange is called when the list changes. */
export function setUpDrafts(campaignUrl, options) {
  campaign = campaignUrl;
  hooks = options;
  $("#drafts-queue").addEventListener("click", ({ target }) => change(target, queueSelected));
  $("#drafts-close").addEventListener("click", () => $("#drafts-dialog").close());
  $("#drafts-button").addEventListener("click", () => {
    $("#menu").hidePopover();
    openReview();
  });
}
