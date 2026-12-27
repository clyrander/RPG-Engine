/** The blueprint being written in the New Campaign wizard. It stays in this browser tab until
 *  the campaign is created. blueprintfields.json describes its parts. */

import { api } from "./api.js";

export const MATURE_RATINGS = ["nsfw", "explicit"]; // the same as in schemas/common.py

const STORAGE_KEY = "campaign-draft";
// The lists whose names are used elsewhere, and those where an entry can be hidden.
const NAMED = ["locations", "factions", "npcs"];
const HIDEABLE = [(it) => it.locations, (it) => it.npcs, (it) => it.story.side_quests];

let fields = null;
let draft = null;
let spoilers = false;
let changed = false;
let pitch = ""; // the player's idea, which the LLM drafts from
let edits = 0;
let undo = null; // the draft before the LLM last changed it, and the edits made by then
// The name that references to an entry still use, which may be older than its name.
let anchors = new WeakMap();
// Entries the player has made or hidden, which are no surprise to them.
let own = new WeakSet();

export const getDraft = () => draft;
export const hasChanged = () => changed;
export const showsSpoilers = () => spoilers;
export const getPitch = () => pitch;

export async function fetchFields() {
  fields ??= await api("GET", "/static/js/blueprintfields.json");
  return fields;
}

/** Close to name_key() on the server, which decides in the end. */
export function nameKey(name) {
  const folded = name.normalize("NFKC").toLowerCase().replaceAll("ß", "ss").replaceAll("ς", "σ");
  return folded.normalize("NFKC").split(/\s+/).filter(Boolean).join(" ");
}

// --- New parts --------------------------------------------------------------

/** What a part holds once it has been added. */
export function newValue(field) {
  if (field.type === "group") {
    return Object.fromEntries(
      field.fields.map((item) => [item.key, item.optional ? null : newValue(item)]),
    );
  }
  if (field.type === "list") {
    return Array.from({ length: field.exactly ?? 0 }, () => newValue(field.of));
  }
  if (field.type === "classes") return [];
  if (field.type === "check") return field.default ?? false;
  const isText = field.type === "text" || field.type === "area";
  return field.default ?? (isText && !field.nullable ? "" : null);
}

/** Whether a part holds nothing that somebody has written. */
export function isBlank(field, value) {
  if (field.type === "group") {
    const parts = field.fields.filter((item) => !item.elsewhere);
    return value === null || parts.every((item) => isBlank(item, value[item.key]));
  }
  if (Array.isArray(value)) return value.length === 0;
  return value === null || value === "" || value === newValue(field);
}

/** An entry for a list, known to be the player's own. */
export function newEntry(field) {
  const entry = newValue(field.of);
  if (field.of.type === "group") {
    anchors.set(entry, "");
    own.add(entry);
  }
  return entry;
}

// --- Keeping it -------------------------------------------------------------

const capture = () => ({
  draft,
  pitch,
  spoilers,
  changed,
  anchors: NAMED.map((group) => draft[group].map((entry) => anchors.get(entry))),
  own: HIDEABLE.map((list) => list(draft).map((entry) => own.has(entry))),
});

/** The opposite of capture(). */
function load(state) {
  NAMED.forEach((group, index) => {
    state.draft[group].forEach((entry, n) => anchors.set(entry, state.anchors[index][n]));
  });
  HIDEABLE.forEach((list, index) => {
    list(state.draft).forEach((entry, n) => state.own[index][n] && own.add(entry));
  });
  ({ draft, spoilers, changed } = state);
  pitch = state.pitch ?? "";
}

function store() {
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(capture()));
  } catch {
    // Without storage, the draft lasts for as long as the page is open.
  }
}

/** Remember an edit, so that it survives a reload of the page. */
export function saveDraft() {
  changed = true;
  edits += 1;
  store();
}

export function setPitch(text) {
  pitch = text;
  if (draft) store();
}

/** Start from a blueprint that the server has filled in, or from an empty one. The pitch goes
 *  with an empty one, but has nothing to do with somebody else's campaign. */
export function startDraft(blueprint = null, { keepPitch = blueprint === null } = {}) {
  draft = blueprint ?? newValue(fields);
  // Nobody can be surprised by what they write themselves.
  spoilers = blueprint === null;
  changed = false;
  undo = null;
  if (!keepPitch) pitch = "";
  anchors = new WeakMap();
  own = new WeakSet();
  for (const group of NAMED) for (const entry of draft[group]) anchors.set(entry, entry.name);
  store();
}

/** Continue with the draft from before a reload. Returns whether there is one. */
export function restoreDraft() {
  try {
    const state = JSON.parse(sessionStorage.getItem(STORAGE_KEY));
    if (!state) return false;
    load(state);
    return true;
  } catch {
    return false; // left by another version of the app
  }
}

export function forgetDraft() {
  changed = false;
  sessionStorage.removeItem(STORAGE_KEY);
}

// --- Drafted by the LLM -----------------------------------------------------

/** Replace whole sections. What was the player's own stays so, but new entries can be a
 *  surprise. With together, Undo also takes back the sections replaced just before. */
export function replaceSections(sections, { together = false } = {}) {
  if (!together || !undo) undo = { state: JSON.stringify(capture()) };
  const old = { ...draft };
  Object.assign(draft, sections);
  const keyOf = (entry) => nameKey(entry?.name ?? entry?.title ?? "");
  const before = (entries, entry, index) =>
    [entries[index], ...entries].find((it) => it && keyOf(it) === keyOf(entry));
  for (const group of NAMED) {
    draft[group].forEach((entry, index) => {
      const known = before(old[group], entry, index);
      anchors.set(entry, known ? anchors.get(known) : entry.name);
    });
  }
  for (const list of HIDEABLE) {
    list(draft).forEach((entry, index) => {
      if (own.has(before(list(old), entry, index))) own.add(entry);
    });
  }
  saveDraft();
  undo.edits = edits;
}

export const canUndo = () => undo !== null;
/** Whether Undo would also take back something that the player has done since. */
export const hasEditsToLose = () => undo.edits !== edits;

export function forgetUndo() {
  undo = null;
}

export function undoDrafting() {
  const now = { pitch, spoilers };
  load(JSON.parse(undo.state));
  ({ pitch, spoilers } = now);
  undo = null;
  saveDraft();
}

// --- Spoilers ---------------------------------------------------------------

export function setSpoilers(value) {
  spoilers = value;
  store();
}

/** Keep showing an entry that the player has just made unknown. */
export const claim = (entry) => own.add(entry);

export const isHidden = (entry) => !spoilers && entry?.known === false && !own.has(entry);

/** Whether a name belongs to something hidden in one of the lists. */
export function isHiddenName(name, groups) {
  const key = nameKey(name ?? "");
  const named = groups.flatMap((group) => draft[group]).filter((it) => nameKey(it.name) === key);
  return key !== "" && named.length > 0 && named.every(isHidden);
}

/** The names to suggest, without those of hidden entries. */
export const namesIn = (groups) =>
  groups
    .flatMap((group) => draft[group])
    .filter((entry) => entry.name && !isHidden(entry))
    .map((entry) => entry.name);

/** The parts that a path such as npcs.2.location goes through, as far as they are known. */
export function walk(path) {
  const steps = [];
  let field = fields;
  let value = draft;
  for (const part of path.split(".")) {
    const list = field.type === "list" ? field : null;
    field = list ? list.of : field.fields?.find((item) => item.key === part);
    if (!field) break;
    value = value?.[part];
    steps.push({ field, value, list, part });
  }
  return steps;
}

/** Whether an issue would tell something that is hidden now. */
export function isSecretIssue({ path, message, spoiler }) {
  if (spoilers) return false;
  const steps = walk(path);
  if (steps.some(({ field, value }) => field.spoiler || isHidden(value))) return true;
  if (spoiler && !steps.some(({ value }) => value instanceof Object && own.has(value))) return true;
  // Such as a known place that is inside a hidden one.
  const hidden = NAMED.flatMap((group) => draft[group].filter(isHidden));
  const text = nameKey(message);
  return hidden.some((entry) => nameKey(entry.name) && text.includes(nameKey(entry.name)));
}

// --- Renaming ---------------------------------------------------------------

function eachReference(field, holder, key, visit) {
  const value = holder[key];
  if (value === null || value === undefined) return;
  if (field.ref) visit(holder, key, field.ref);
  else if (field.type === "list") {
    value.forEach((_, index) => eachReference(field.of, value, index, visit));
  } else if (field.type === "group") {
    for (const item of field.fields) eachReference(item, value, item.key, visit);
  }
}

/** The entries of a list whose references can follow them to their new names. */
function readyToMove(entries) {
  const keys = new Map(entries.map((entry) => [entry, nameKey(entry.name)]));
  const isUnique = (entry) => entries.filter((it) => keys.get(it) === keys.get(entry)).length === 1;
  let ready = entries.filter(
    (entry) => entry.name.trim() !== anchors.get(entry) && keys.get(entry) && isUnique(entry),
  );
  // A name that references still use for another entry is not free. Entries that swap names
  // free each other's, so they move together.
  for (;;) {
    const staying = entries.filter((entry) => !ready.includes(entry));
    const inUse = new Set(staying.map((entry) => nameKey(anchors.get(entry))));
    const free = ready.filter((entry) => !inUse.has(keys.get(entry)));
    if (free.length === ready.length) return ready;
    ready = free;
  }
}

/** Let references follow entries with new names. While a name is empty or used twice, they
 *  keep the old one, as nobody could tell the entries apart afterwards. */
export function settleNames() {
  for (;;) {
    const moving = NAMED.flatMap((group) => readyToMove(draft[group]));
    if (moving.length === 0) return;
    eachReference(fields, { draft }, "draft", (holder, key, groups) => {
      const target = nameKey(holder[key] ?? "");
      const meant = groups
        .flatMap((group) => draft[group])
        .filter((entry) => target && nameKey(anchors.get(entry)) === target);
      if (meant.length === 1 && moving.includes(meant[0])) holder[key] = meant[0].name.trim();
    });
    for (const entry of moving) anchors.set(entry, entry.name.trim());
    saveDraft();
  }
}
