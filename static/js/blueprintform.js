/** The sections of the Review step, made from blueprintfields.json. Each one is filled in when
 *  it is opened, as a draft can have hundreds of entries. */

import { dropIssues, paintIssues } from "./blueprintissues.js";
import { actions, button, element } from "./dom.js";
import {
  claim,
  getDraft,
  isBlank,
  isHidden,
  isHiddenName,
  namesIn,
  newEntry,
  newValue,
  saveDraft,
  settleNames,
  showsSpoilers,
} from "./draft.js";
import { draftPart } from "./draftai.js";

const $ = (selector) => document.querySelector(selector);
const form = $("#review-form");
const sections = $("#draft-sections");
const suggestions = $("#draft-suggestions");

// What the LLM can draft: whole sections, and single entries of these lists.
const SECTIONS = [
  "metadata",
  "premise",
  "tone",
  "setting",
  "locations",
  "factions",
  "start",
  "faction_relations",
  "npcs",
  "story",
  "players",
];
const ENTRY_LISTS = [
  "setting.history",
  "locations",
  "factions",
  "faction_relations",
  "npcs",
  "story.acts",
  "story.clocks",
  "story.side_quests",
  "players.backstory_ties",
];

let rules = null;
const opened = new WeakSet(); // the parts of the draft that are unfolded
const fills = new WeakMap(); // folded section -> makes its contents
const syncs = new WeakMap(); // element -> shows the draft as it is now

const capitalize = (text) => text[0].toUpperCase() + text.slice(1);

function syncAll() {
  for (const node of form.querySelectorAll("[data-sync]")) syncs.get(node)?.();
}

function keepInSync(node, update) {
  node.dataset.sync = "";
  syncs.set(node, update);
  update();
}

/** After entries were added, moved or removed, or got new names. */
function settle() {
  settleNames();
  saveDraft();
  syncAll();
}

const unusedMark = () => element("span", "badge badge-quiet", "saved, not yet used in play");

/** The buttons that let the LLM write a section, by whether it has anything yet. */
function draftTools(field, holder) {
  const { key, label } = field;
  const tool = (text, mode) => button(text, `${text}: ${label}`, () => draftPart(key, mode));
  const blank = [tool("Generate", "generate")];
  const written = [tool("Expand", "expand"), tool("Regenerate", "regenerate")];
  // A single text has nothing to add to.
  if (field.type === "area") written.shift();
  const row = actions(...blank, ...written);
  keepInSync(row, () => {
    const isEmpty = isBlank(field, holder[key]);
    for (const node of blank) node.hidden = !isEmpty;
    for (const node of written) node.hidden = isEmpty;
  });
  return row;
}

// --- Single fields ----------------------------------------------------------

function suggest(field) {
  const names = field.ref ? namesIn(field.ref) : Object.keys(rules.species);
  suggestions.replaceChildren(...[...new Set(names)].map((name) => new Option(name, name)));
}

function makeInput(field) {
  if (field.type === "area") {
    const area = element("textarea", "");
    area.rows = field.max > 500 ? 4 : 2;
    return area;
  }
  if (field.type === "choice") {
    const select = element("select", "");
    if (field.nullable) select.append(new Option("Not chosen", ""));
    for (const value of field.options) {
      select.append(new Option(field.labels?.[value] ?? capitalize(value), value));
    }
    return select;
  }
  const input = element("input", "");
  if (field.type === "check") input.type = "checkbox";
  if (field.type === "number") {
    Object.assign(input, { type: "number", step: field.step ?? 1 });
    if (field.least !== undefined) input.min = field.least;
    if (field.most !== undefined) input.max = field.most;
  }
  if (field.ref || field.suggest) {
    input.setAttribute("list", suggestions.id);
    input.addEventListener("focus", () => suggest(field));
  }
  return input;
}

function readInput(field, input) {
  if (field.type === "check") return input.checked;
  if (field.type === "number") return input.value === "" ? null : Number(input.value);
  return field.nullable && !input.value.trim() ? null : input.value;
}

function makeField(field, holder, key, path) {
  const node = element("div", "draft-field");
  node.dataset.path = path;
  const label = element("label", field.type === "check" ? "check" : "");
  const input = makeInput(field);
  const title = element("span", "", field.label);
  if (field.unused) title.append(unusedMark());
  label.append(...(field.type === "check" ? [input, title] : [title, input]));
  // Without maxlength, as the browser would then cut what is pasted without saying so.
  const tooLong = element("p", "error small");
  node.append(label);
  if (field.hint) node.append(element("p", "muted small", field.hint));
  node.append(tooLong, element("div", "issues"));

  const showLength = () => {
    const length = field.max && typeof holder[key] === "string" ? [...holder[key]].length : 0;
    tooLong.hidden = length <= (field.max ?? 0);
    tooLong.textContent = `${length} of ${field.max} characters`;
  };
  keepInSync(input, () => {
    if (field.type === "check") input.checked = holder[key];
    else {
      const concealed = Boolean(field.ref) && isHiddenName(holder[key], field.ref);
      input.disabled = concealed;
      input.placeholder = concealed ? "Hidden" : "";
      input.value = concealed ? "" : (holder[key] ?? "");
    }
    showLength();
  });
  input.addEventListener("input", () => {
    holder[key] = readInput(field, input);
    // Unticking it must not make the entry vanish while it is being edited.
    if (key === "known") claim(holder);
    showLength();
    dropIssues(path);
    saveDraft();
  });
  // Not for each letter, as half a name can be that of something else.
  if (key === "name") input.addEventListener("change", settle);
  return node;
}

function makeClasses(field, holder, key, path) {
  const node = element("fieldset", "");
  node.dataset.path = path;
  const boxes = element("div", "field-pairs");
  for (const name of Object.keys(rules.classes)) {
    const label = element("label", "check");
    const box = element("input", "");
    box.type = "checkbox";
    box.checked = holder[key].includes(name);
    box.addEventListener("input", () => {
      holder[key] = holder[key].filter((item) => item !== name);
      if (box.checked) holder[key].push(name);
      dropIssues(path);
      saveDraft();
    });
    label.append(box, name);
    boxes.append(label);
  }
  node.append(element("legend", "", field.label), boxes, element("div", "issues"));
  return node;
}

// --- Sections ---------------------------------------------------------------

/** A folded section for a group, list or entry. title() gives its heading, and fill(body)
 *  makes what is in it, after any buttons from tools(). */
function makeSection({ value, path, title, unused, tools, fill }) {
  const node = element("details", "draft-part");
  node.dataset.path = path;
  const summary = element("summary", "");
  const heading = element("span", "draft-title");
  keepInSync(heading, () => {
    heading.textContent = title();
  });
  summary.append(heading, " ", element("span", "issue-count"));
  if (unused) summary.append(unusedMark());
  const body = element("div", "draft-body stack");
  body.append(element("div", "issues"));
  node.append(summary, body);
  fills.set(node, () => {
    fills.delete(node);
    if (tools) body.append(tools());
    fill(body);
    paintIssues(node);
  });
  node.addEventListener("toggle", () => {
    if (node.open) unfold(node, value);
    else opened.delete(value);
  });
  if (opened.has(value)) unfold(node, value);
  return node;
}

function unfold(node, value = null) {
  node.open = true;
  if (value) opened.add(value);
  fills.get(node)?.();
}

function fillGroup(field, value, path, body) {
  const parts = field.fields.filter((item) => !item.elsewhere);
  const shown = parts.filter((item) => showsSpoilers() || !item.spoiler);
  body.append(...shown.map((item) => makePart(item, value, item.key, `${path}.${item.key}`)));
  if (shown.length < parts.length) {
    const note = "Secret parts are hidden. Turn on Show spoilers to edit them.";
    body.append(element("p", "muted small", note));
  }
}

function makeGroup(field, holder, key, path) {
  const value = holder[key];
  const redraw = (node) => {
    const next = makePart(field, holder, key, path);
    node.replaceWith(next);
    dropIssues();
    saveDraft();
    syncAll();
    return next;
  };
  if (value === null) {
    const node = element("div", "draft-field");
    node.dataset.path = path;
    const title = element("p", "", field.label);
    if (field.unused) title.append(unusedMark());
    const add = button("Add", `Add: ${field.label}`, () => {
      holder[key] = newValue(field);
      const next = redraw(node);
      unfold(next, holder[key]);
      next.querySelector("summary").focus();
    });
    node.append(title);
    if (field.hint) node.append(element("p", "muted small", field.hint));
    node.append(element("div", "issues"), actions(add));
    return node;
  }
  const node = makeSection({
    value,
    path,
    title: () => field.label,
    unused: field.unused,
    tools: SECTIONS.includes(path) ? () => draftTools(field, holder) : null,
    fill(body) {
      if (field.hint) body.append(element("p", "muted small", field.hint));
      fillGroup(field, value, path, body);
      if (!field.optional) return;
      const remove = () => {
        if (!confirm(`Remove "${field.label}" and everything in it?`)) return;
        holder[key] = null;
        redraw(node).querySelector("button").focus();
      };
      body.append(actions(button("Remove", `Remove: ${field.label}`, remove, "danger")));
    },
  });
  return node;
}

// --- Lists ------------------------------------------------------------------

const visibleIn = (entries) => [...entries.keys()].filter((n) => !isHidden(entries[n]));

function titleOf(field, entry, index) {
  const title = entry[field.title];
  // A relation is named after its two factions, which are never hidden.
  const text = Array.isArray(title) ? title.filter(Boolean).join(" and ") : title;
  return text?.trim() || `New ${field.noun} (${index + 1})`;
}

/** The buttons that move or remove an entry. */
function entryTools(entries, index, path, name, needsConsent, redraw) {
  const visible = visibleIn(entries);
  const place = visible.indexOf(index);
  // Past any hidden entries, or it would look as if nothing happened.
  const move = (other) => () => {
    [entries[index], entries[other]] = [entries[other], entries[index]];
    redraw();
  };
  const remove = () => {
    if (needsConsent && !confirm(`Remove "${name()}"?`)) return;
    entries.splice(index, 1);
    redraw();
  };
  const row = actions();
  const [before, after] = [visible[place - 1], visible[place + 1]];
  if (before !== undefined) row.append(button("Up", `Move ${name()} up`, move(before)));
  if (after !== undefined) row.append(button("Down", `Move ${name()} down`, move(after)));
  if (ENTRY_LISTS.includes(path.slice(0, path.lastIndexOf(".")))) {
    const again = () => draftPart(path, "regenerate", name());
    row.append(button("Regenerate", `Regenerate ${name()}`, again));
  }
  row.append(button("Remove", `Remove ${name()}`, remove, "danger"));
  return row;
}

function makeEntry(field, entries, index, path, redraw) {
  if (field.of.type !== "group") {
    const name = () => `${capitalize(field.noun)} ${index + 1}`;
    const part = makePart({ ...field.of, label: name() }, entries, index, path);
    if (field.exactly) return part;
    const row = element("div", "draft-row");
    row.append(part, entryTools(entries, index, path, name, false, redraw));
    return row;
  }
  const entry = entries[index];
  const name = () => titleOf(field, entry, index);
  const node = makeSection({
    value: entry,
    path,
    title: name,
    fill(body) {
      fillGroup(field.of, entry, path, body);
      body.append(entryTools(entries, index, path, name, true, redraw));
    },
  });
  node.addEventListener("input", () => {
    syncs.get(node.querySelector(":scope > summary > .draft-title"))();
  });
  return node;
}

function makeList(field, holder, key, path) {
  const entries = holder[key];
  const fill = (body) => {
    const rows = element("div", "stack");
    const hiddenNote = element("p", "muted small");
    const add = button(`Add ${field.noun}`, `Add ${field.noun}`, () => {
      const entry = newEntry(field);
      entries.push(entry);
      if (entry instanceof Object) opened.add(entry);
      draw();
      dropIssues(path);
      settle();
      rows.lastElementChild.querySelector("input, select, textarea")?.focus();
    });
    const draw = () => {
      const visible = visibleIn(entries);
      rows.replaceChildren(
        ...visible.map((n) => makeEntry(field, entries, n, `${path}.${n}`, redraw)),
      );
      const hidden = entries.length - visible.length;
      hiddenNote.textContent = `${hidden} more, hidden. Turn on Show spoilers to see them.`;
      hiddenNote.hidden = hidden === 0;
      add.disabled = entries.length >= field.max;
    };
    const redraw = () => {
      draw();
      // The paths of the issues may now belong to other entries.
      dropIssues();
      settle();
      add.focus();
    };
    if (field.hint) body.append(element("p", "muted small", field.hint));
    body.append(rows, hiddenNote);
    if (!field.exactly) body.append(actions(add));
    draw();
  };
  const count = () => (entries.length && !field.exactly ? ` (${entries.length})` : "");
  const title = () => `${field.label}${count()}`;
  const tools = SECTIONS.includes(path) ? () => draftTools(field, holder) : null;
  return makeSection({ value: entries, path, title, unused: field.unused, tools, fill });
}

function makePart(field, holder, key, path) {
  if (field.type === "group") return makeGroup(field, holder, key, path);
  if (field.type === "list") return makeList(field, holder, key, path);
  if (field.type === "classes") return makeClasses(field, holder, key, path);
  return makeField(field, holder, key, path);
}

// --- The page ---------------------------------------------------------------

/** Show the draft from the start, such as when another one has been chosen. */
export function renderSections(fields, tables) {
  rules = tables;
  const shown = fields.fields.filter((field) => !field.elsewhere);
  sections.replaceChildren(
    ...shown.map((field) => makePart(field, getDraft(), field.key, field.key)),
  );
  const premise = fields.fields.find((field) => field.key === "premise");
  $("#premise-tools").replaceChildren(draftTools(premise, getDraft()));
  paintIssues(form);
}

/** Show the buttons that fit what has been written. */
form.addEventListener("input", ({ target }) => {
  const row = target.closest("#draft-sections > details, [data-path=premise]");
  const tools = row?.querySelector(":scope > .draft-body > .actions, #premise-tools > .actions");
  if (tools) syncs.get(tools)?.();
});

/** Unfold the way to a field and move to it. */
export function goToField(path) {
  const find = (part) => form.querySelector(`[data-path="${CSS.escape(part)}"]`);
  const parts = path.split(".");
  let found = null;
  for (let end = 1; end <= parts.length && !find(path); end += 1) {
    found = find(parts.slice(0, end).join(".")) ?? found;
    if (found?.matches("details")) unfold(found);
  }
  found = find(path) ?? found;
  if (!found) return;
  // It may have been filled in earlier and then folded again.
  for (let node = found.closest("details"); node; node = node.parentElement.closest("details")) {
    node.open = true;
  }
  found.scrollIntoView({ block: "center" });
  const target = found.matches("details") ? "summary" : "input, select, textarea, button";
  found.querySelector(target)?.focus({ preventScroll: true });
}
