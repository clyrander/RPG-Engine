/** The first step of a new campaign: an empty draft, a preset or a file. Also saving the draft
 *  as a file. */

import { api, runAction, showMessage } from "./api.js";
import { checkDraft } from "./blueprintissues.js";
import { actions, button, element } from "./dom.js";
import { hasChanged, startDraft } from "./draft.js";

const $ = (selector) => document.querySelector(selector);
const step = $("#start-step");
const error = $("#start-error");
const presets = $("#preset-list");
const file = $("#blueprint-file");

const MAX_PROBLEMS = 5;
let busy = false;

/** Whether a new draft may take the place of this one. */
export const mayReplace = () =>
  !hasChanged() || confirm("Replace the draft you are working on? Export it first to keep it.");

/** Start from what fetchBlueprint gives, unless something else is on its way. */
function choose(fetchBlueprint, onChosen) {
  if (busy || !mayReplace()) return;
  busy = true;
  step.setAttribute("aria-busy", "true");
  runAction(error, async () => {
    try {
      startDraft(await fetchBlueprint());
      onChosen();
    } finally {
      busy = false;
      step.removeAttribute("aria-busy");
    }
  });
}

async function readFile(chosen) {
  let content;
  try {
    content = JSON.parse(await chosen.text());
  } catch {
    throw new Error(`${chosen.name} is not a JSON file.`);
  }
  try {
    return (await api("POST", "/api/blueprints/validate", content)).blueprint;
  } catch (problem) {
    if (problem.code !== "validation_error") throw problem;
    const { issues } = problem;
    const lines = issues
      .slice(0, MAX_PROBLEMS)
      .map(({ path, message }) => (path ? `${path}: ${message}` : message));
    if (issues.length > MAX_PROBLEMS) lines.push(`and ${issues.length - MAX_PROBLEMS} more`);
    throw new Error(`${chosen.name} is not a valid campaign file. ${lines.join("; ")}`);
  }
}

function presetEntry(preset, onChosen) {
  const row = element("li", "entry");
  const about = [preset.content_rating, ...preset.tags].join(" · ");
  const fetchPreset = () => api("GET", `/api/blueprints/${encodeURIComponent(preset.id)}`);
  row.append(
    element("p", "entry-title", preset.title),
    element("p", "", preset.summary),
    element("p", "muted small", about),
    actions(button("Use", `Use ${preset.title}`, () => choose(fetchPreset, onChosen))),
  );
  return row;
}

/** Connect the step. onChosen runs once there is a new draft. */
export function setUpStart(onChosen) {
  $("#start-blank").addEventListener("click", () => choose(async () => null, onChosen));
  $("#import-blueprint").addEventListener("click", () => file.click());
  file.addEventListener("change", () => {
    const [chosen] = file.files;
    file.value = ""; // so that the same file can be chosen again
    if (chosen) choose(() => readFile(chosen), onChosen);
  });
  return runAction(error, async () => {
    const found = await api("GET", "/api/blueprints");
    presets.replaceChildren(...found.map((preset) => presetEntry(preset, onChosen)));
  });
}

/** Save the draft as a file. One with errors can be exported too, as long as it follows the
 *  format, since it could not be imported again otherwise. */
export async function exportDraft(status) {
  const { blueprint } = await checkDraft();
  if (!blueprint) {
    throw new Error("Some fields are missing or invalid. Correct them before you export.");
  }
  const { title } = blueprint.metadata;
  const name = title.replace(/[^\p{L}\p{N}]+/gu, "_").replace(/^_+|_+$/g, "") || "campaign";
  const content = `${JSON.stringify(blueprint, null, 2)}\n`;
  const link = element("a", "");
  link.href = URL.createObjectURL(new Blob([content], { type: "application/json" }));
  link.download = `${name.slice(0, 80)}.json`;
  link.click();
  // Some browsers have not read it yet when click() returns.
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
  showMessage(status, "Exported. The file has every secret of the campaign in it.");
}
