/** What is wrong with the draft: asking the server, and showing it in a list and by field.
 *  A part with a path has data-path, and an element with the class "issues" for its own. */

import { api } from "./api.js";
import { button, element } from "./dom.js";
import { getDraft, isSecretIssue, settleNames, walk } from "./draft.js";

const $ = (selector) => document.querySelector(selector);
const panel = $("#issue-panel");
const list = $("#issue-list");
const hiddenNote = $("#issue-hidden");

let errors = [];
let warnings = [];
let onGo = () => {};

const count = (number, noun) => `${number} ${noun}${number === 1 ? "" : "s"}`;

/** Such as "People › Odila Marsh › Location". */
function placeOf(path) {
  const names = walk(path).map(({ field, value, list: parent, part }) => {
    if (!parent) return field.label;
    const title = parent.title && value?.[parent.title];
    return typeof title === "string" && title
      ? title.slice(0, 60)
      : `${parent.noun} ${Number(part) + 1}`;
  });
  return names.filter(Boolean).join(" › ") || "The campaign";
}

/** The issues that may be shown, as text, and how many are left out. */
export function describeIssues(issues) {
  const shown = issues.filter((issue) => !isSecretIssue(issue));
  const texts = shown.map((issue) => `${placeOf(issue.path)}: ${issue.message}`);
  return { shown, texts, hidden: issues.length - shown.length };
}

/** Say how many issues are in hidden parts, or nothing. */
export function describeHidden(errorCount, warningCount) {
  const parts = [];
  if (errorCount) parts.push(count(errorCount, "error"));
  if (warningCount) parts.push(count(warningCount, "warning"));
  if (parts.length === 0) return "";
  return `Hidden parts have ${parts.join(" and ")}. Turn on Show spoilers to see more.`;
}

function rows(issues, kind) {
  const { shown, texts } = describeIssues(issues);
  return shown.map((issue, index) => {
    const row = element("li", kind);
    const text = `${kind === "error" ? "Error" : "Warning"}: ${texts[index]}`;
    row.append(button(text, `${text}. Go to the field`, () => onGo(issue.path), "link"));
    return row;
  });
}

/** Show the issues beside the fields in root. Needed after making new fields. */
export function paintIssues(root) {
  const visible = [
    ...errors.map((issue) => ({ ...issue, kind: "error" })),
    ...warnings.map((issue) => ({ ...issue, kind: "warning" })),
  ].filter((issue) => !isSecretIssue(issue));
  const nodes = [...root.querySelectorAll("[data-path]")];
  if (root.matches?.("[data-path]")) nodes.push(root);
  for (const node of nodes) {
    const { path } = node.dataset;
    const here = visible.filter((issue) => issue.path === path);
    const slot = node.querySelector(":scope > .issues, :scope > .draft-body > .issues");
    slot?.replaceChildren(...here.map(({ kind, message }) => element("p", kind, message)));
    const inside = visible.filter((it) => it.path === path || it.path.startsWith(`${path}.`));
    const mark = node.querySelector(":scope > summary > .issue-count");
    if (mark) mark.textContent = inside.length ? count(inside.length, "issue") : "";
    const isInvalid = here.some(({ kind }) => kind === "error");
    const control = node.querySelector(":scope > label > :is(input, select, textarea)");
    if (isInvalid) control?.setAttribute("aria-invalid", "true");
    else control?.removeAttribute("aria-invalid");
  }
}

export function showIssues() {
  const hiddenErrors = describeIssues(errors).hidden;
  const hiddenWarnings = describeIssues(warnings).hidden;
  list.replaceChildren(...rows(errors, "error"), ...rows(warnings, "warning"));
  hiddenNote.textContent = describeHidden(hiddenErrors, hiddenWarnings);
  hiddenNote.hidden = !hiddenNote.textContent;
  panel.hidden = errors.length + warnings.length === 0;
  paintIssues($("#review-form"));
}

/** Forget the issues of a field that was edited, or all of them once entries have moved, as
 *  their paths may then belong to something else. */
export function dropIssues(path = null) {
  if (errors.length + warnings.length === 0) return;
  const stays = (issue) => path !== null && issue.path !== path;
  errors = errors.filter(stays);
  warnings = warnings.filter(stays);
  showIssues();
}

/** Check the draft and show what is wrong. blueprint is the draft with its defaults, or null
 *  if it does not follow the format. */
export async function checkDraft() {
  settleNames();
  let blueprint = null;
  try {
    ({ blueprint, errors, warnings } = await api(
      "POST",
      "/api/blueprints/validate",
      getDraft(),
    ));
  } catch (error) {
    if (error.code !== "validation_error" || error.issues.length === 0) throw error;
    errors = error.issues;
    warnings = [];
  }
  showIssues();
  return { blueprint, errors, warnings };
}

/** go(path) shows the field of an issue. */
export function setUpIssues(go) {
  onGo = go;
}
