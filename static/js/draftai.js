/** Drafting a campaign with the LLM. The server only answers with the sections it was asked
 *  for, and the draft stays in the browser. While it writes, the steps are locked, so that the
 *  answer cannot replace something the player has just written. */

import { api } from "./api.js";
import { mayReplace } from "./campaignstart.js";
import {
  MATURE_RATINGS,
  canUndo,
  forgetUndo,
  getDraft,
  getPitch,
  hasEditsToLose,
  isBlank,
  newValue,
  replaceSections,
  saveDraft,
  setPitch,
  settleNames,
  startDraft,
  undoDrafting,
} from "./draft.js";

const $ = (selector) => document.querySelector(selector);
const panel = $("#draft-panel");
const message = $("#draft-message");
const cancelButton = $("#draft-cancel");
const undoButton = $("#draft-undo");
const closeButton = $("#draft-close");
const pitchField = $("#pitch");

// The cast is written last, as it lives in the world.
const WORLD = ["metadata", "premise", "tone", "setting", "locations", "factions", "start"];
const CAST = ["faction_relations", "npcs", "story", "players"];
const PARTS = [
  ["Writing the setting and the factions, part 1 of 2…", WORLD],
  ["Writing the people and the story, part 2 of 2…", CAST],
];

let fields = null;
let onNewDraft = () => {};
let onChange = () => {};
let running = null; // stops the request that is under way
let agreedTo = null; // the rating that the player has confirmed being old enough for

const fieldOf = (key) => fields.fields.find((field) => field.key === key);

// --- The panel --------------------------------------------------------------

function report(text, isError = false) {
  message.textContent = text;
  message.classList.toggle("error", isError);
  cancelButton.hidden = !running;
  undoButton.hidden = Boolean(running) || !canUndo();
  closeButton.hidden = Boolean(running);
  // Closing it gives up the chance to undo.
  closeButton.textContent = canUndo() ? "Keep" : "Close";
  panel.hidden = false;
}

function finish(text, isError = false) {
  report(text, isError);
  closeButton.focus({ preventScroll: true });
}

/** The panel is about the draft, so it only follows to the step that shows it. */
export function followStep(name) {
  if (!running) panel.hidden = name !== "review" || !canUndo();
}

function describe(error) {
  if (error.code === "cancelled") {
    return "Cancelled. The provider may still charge for what was under way.";
  }
  if (error.code !== "validation_error") return error.message;
  if (error.issues.some(({ path }) => path === "pitch")) {
    return "Your idea is too long. It can be at most 4000 characters.";
  }
  // Without the list, as the fields may be secret.
  return "Some fields are missing or invalid. Press Check to find them, and correct them first.";
}

/** Run something that asks the LLM, with the steps locked. Returns whether it went well.
 *  hint() is added to the message about a failure. */
async function whileLocked(action, hint = () => "") {
  running = new AbortController();
  const steps = document.querySelectorAll("[data-step]");
  for (const step of steps) step.inert = true;
  let problem = null;
  try {
    await action();
  } catch (error) {
    problem = error;
  }
  running = null;
  for (const step of steps) step.inert = false;
  if (!problem) return true;
  if (problem.status === 401) location.assign("/login");
  else finish(`${describe(problem)}${hint()}`, problem.code !== "cancelled");
  return false;
}

// --- Asking -----------------------------------------------------------------

function agrees(rating) {
  if (!MATURE_RATINGS.includes(rating) || agreedTo === rating) return true;
  const question = `Are you 18 or older, and do you want a draft with the rating "${rating}"?`;
  if (!confirm(question)) return false;
  agreedTo = rating;
  return true;
}

/** The player has chosen another rating or campaign, which they have not agreed to. */
export function withdrawConsent() {
  agreedTo = null;
}

async function ask(text, blueprint, sections, { mode = "generate", entry = null } = {}) {
  report(`${text} This can take a few minutes.`);
  cancelButton.focus({ preventScroll: true });
  const body = {
    pitch: getPitch(),
    blueprint,
    sections,
    mode,
    entry,
    confirm_mature: agreedTo === blueprint.content_rating,
  };
  const { signal } = running;
  return (await api("POST", "/api/blueprints/generate", body, { signal })).sections;
}

/** Let the LLM write a section such as npcs, or the entry npcs.2 with the given name. */
export async function draftPart(path, mode, name = null) {
  if (running || !agrees(getDraft().content_rating)) return;
  const [section] = path.split(".");
  const title = name ?? fieldOf(section).label;
  const entry = path === section ? null : path;
  settleNames();
  const isDone = await whileLocked(async () => {
    const written = await ask(`Writing: ${title}…`, getDraft(), [section], { mode, entry });
    replaceSections(written);
  });
  if (!isDone) return;
  onChange(path);
  finish(`Drafted: ${title}.`);
}

/** Write every section that is still empty, in the same two parts as a whole campaign. */
async function draftRest() {
  if (running || !agrees(getDraft().content_rating)) return;
  settleNames();
  let found = false;
  const isDone = await whileLocked(
    async () => {
      for (const [text, group] of PARTS) {
        const empty = group.filter((key) => isBlank(fieldOf(key), getDraft()[key]));
        if (empty.length === 0) continue;
        replaceSections(await ask(text, getDraft(), empty), { together: found });
        found = true;
        onChange();
      }
    },
    () => (found ? " The first part is kept." : ""),
  );
  if (!isDone) return;
  finish(found ? "The empty sections are drafted." : "Every section has something in it already.");
}

/** Make a whole campaign from the pitch. The old draft stays until the first part is here. */
async function draftCampaign() {
  if (running) return;
  if (!getPitch().trim()) {
    report("Write a few words about your idea first.", true);
    pitchField.focus();
    return;
  }
  if (!mayReplace()) return;
  const blueprint = { ...newValue(fields), content_rating: $("#pitch-rating").value };
  withdrawConsent();
  if (!agrees(blueprint.content_rating)) return;
  let isStarted = false;
  const isDone = await whileLocked(
    async () => {
      const [[worldText], [castText]] = PARTS;
      const world = await ask(worldText, blueprint, WORLD);
      startDraft({ ...blueprint, ...world }, { keepPitch: true });
      // It has cost something, so it is not replaced without asking.
      saveDraft();
      isStarted = true;
      onNewDraft();
      replaceSections(await ask(castText, getDraft(), CAST));
      // Undo would only take back this half of the campaign.
      forgetUndo();
      onChange();
    },
    () => (isStarted ? " The first part is kept. Press Draft empty sections to go on." : ""),
  );
  if (!isDone) return;
  finish("Your campaign is drafted. The plot and the secrets stay hidden until you show spoilers.");
}

// --- The page ---------------------------------------------------------------

function undo() {
  const question = "Undo the draft? What you have changed since then is lost too.";
  if (hasEditsToLose() && !confirm(question)) return;
  undoDrafting();
  onChange();
  finish("The draft was undone.");
}

/** Show the pitch that belongs to the draft. */
export function showPitch() {
  pitchField.value = getPitch();
}

/** Connect the buttons. opened() shows a new draft, and changed(path) what was replaced. */
export function setUpDrafting(table, { opened, changed }) {
  fields = table;
  onNewDraft = opened;
  onChange = changed;
  // It may have been written while the page was loading.
  if (!getPitch()) setPitch(pitchField.value);
  pitchField.addEventListener("input", () => setPitch(pitchField.value));
  $("#draft-campaign").addEventListener("click", draftCampaign);
  $("#draft-rest").addEventListener("click", draftRest);
  cancelButton.addEventListener("click", () => running?.abort());
  undoButton.addEventListener("click", undo);
  closeButton.addEventListener("click", () => {
    forgetUndo();
    panel.hidden = true;
  });
}
