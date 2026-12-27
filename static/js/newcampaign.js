/** The New Campaign wizard. The draft stays in the browser until the last step creates
 *  everything at once. */

import { api, handleSubmit, isUnclear, runAction, showMessage } from "./api.js";
import { goToField, renderSections } from "./blueprintform.js";
import {
  checkDraft,
  describeHidden,
  describeIssues,
  dropIssues,
  setUpIssues,
  showIssues,
} from "./blueprintissues.js";
import { exportDraft, setUpStart } from "./campaignstart.js";
import { element, stats } from "./dom.js";
import {
  followStep,
  setUpDrafting,
  showPitch,
  withdrawConsent,
} from "./draftai.js";
import {
  MATURE_RATINGS,
  fetchFields,
  forgetDraft,
  getDraft,
  hasChanged,
  isHiddenName,
  restoreDraft,
  saveDraft,
  setSpoilers,
  showsSpoilers,
} from "./draft.js";
import "./help.js";
import { hasParty, openParty, readParty, setUpParty } from "./partyform.js";
import { fetchRules } from "./rules.js";
import { guardLeaving, setUpSteps } from "./wizard.js";
import { loadWorld, openPreview, readWorld, setUpPreview } from "./worldpreview.js";

const $ = (selector) => document.querySelector(selector);
const reviewForm = $("#review-form");
const reviewError = $("#review-error");
const reviewStatus = $("#review-status");
const partyForm = $("#party-form");
const partyError = $("#party-error");
const spoilerBox = $("#show-spoilers");
const matureBox = $("#confirm-mature");

let fields = null;
let rules = null;
let warnings = [];
let world = null;
let characters = [];
let creating = false;
let created = false;

const show = setUpSteps((name) => {
  if (name === "start") $("#start-continue").hidden = !getDraft();
  if (name === "world") openPreview();
  followStep(name);
});

// --- Review -----------------------------------------------------------------

const inputs = reviewForm.elements;

function showRuleset() {
  const own = inputs.ruleset.value === "other";
  $("#own-ruleset").hidden = !own;
  $("#ruleset-note").hidden = !own;
}

/** Fill in the fields above the sections. */
function showTop() {
  const draft = getDraft();
  inputs.display_name.value = draft.metadata.title;
  inputs.description.value = draft.premise;
  const isOwn = draft.system_tag !== "dnd5e";
  inputs.ruleset.value = isOwn ? "other" : "dnd5e";
  inputs.system_tag.value = isOwn ? draft.system_tag : "";
  inputs.content_rating.value = draft.content_rating;
  spoilerBox.checked = showsSpoilers();
  showRuleset();
}

/** Show another draft in every step. */
function openDraft() {
  showTop();
  showPitch();
  matureBox.checked = false;
  showMessage(reviewError, "");
  showMessage(reviewStatus, "");
  dropIssues();
  renderSections(fields, rules);
  loadWorld(getDraft().start);
  show("review");
}

/** Show what the LLM has changed, or an undo of it. path is the part, if it was only one. */
function showDrafted(path = null) {
  showTop();
  showMessage(reviewError, "");
  showMessage(reviewStatus, "");
  dropIssues();
  renderSections(fields, rules);
  // Another part does not change the world, whose preview the player may have liked.
  if (path === null || path === "start") loadWorld(getDraft().start);
  if (path !== null) goToField(path);
}

/** Let a field above the sections change the draft. */
function connect(name, path, change) {
  inputs[name].addEventListener("input", () => {
    change(getDraft(), inputs[name].value);
    dropIssues(path);
    saveDraft();
  });
}

connect("display_name", "metadata.title", (draft, value) => {
  draft.metadata.title = value;
});
connect("description", "premise", (draft, value) => {
  draft.premise = value;
});
connect("system_tag", "system_tag", (draft, value) => {
  draft.system_tag = value;
});
connect("ruleset", "system_tag", (draft, value) => {
  draft.system_tag = value === "other" ? inputs.system_tag.value : value;
  showRuleset();
});
connect("content_rating", "content_rating", (draft, value) => {
  draft.content_rating = value;
  // The consent was to another rating.
  matureBox.checked = false;
  withdrawConsent();
});

spoilerBox.addEventListener("change", () => {
  setSpoilers(spoilerBox.checked);
  renderSections(fields, rules);
  showIssues();
});

// Enter in a field would otherwise leave the step.
reviewForm.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && event.target.matches("input")) event.preventDefault();
});

handleSubmit(reviewForm, reviewError, async () => {
  showMessage(reviewStatus, "");
  const review = await checkDraft();
  if (review.errors.length > 0) throw new Error("Correct the errors above to go on.");
  warnings = review.warnings;
  show("world");
});

$("#check-draft").addEventListener("click", () =>
  runAction(reviewError, async () => {
    showMessage(reviewStatus, "");
    const review = await checkDraft();
    if (review.errors.length + review.warnings.length > 0) return;
    showMessage(reviewStatus, "No problems found.");
  }),
);

$("#export-draft").addEventListener("click", () => {
  showMessage(reviewStatus, "");
  runAction(reviewError, () => exportDraft(reviewStatus));
});

// --- World ------------------------------------------------------------------

handleSubmit($("#world-form"), $("#world-error"), async () => {
  world = await readWorld();
  if (!world) return;
  await openParty(getDraft());
  show("party");
});

// --- Party ------------------------------------------------------------------

handleSubmit(partyForm, partyError, async () => {
  characters = readParty();
  openCreate();
});

// Enter would otherwise go on with a half-filled form.
partyForm.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && event.target.matches("input")) event.preventDefault();
});

$("#party-later").addEventListener("click", () => {
  if (hasParty() && !confirm("Go on without these characters?")) return;
  showMessage(partyError, "");
  characters = [];
  openCreate();
});

// --- Create -----------------------------------------------------------------

function openCreate() {
  const draft = getDraft();
  const rating = inputs.content_rating.selectedOptions[0].textContent;
  const place = draft.start.location;
  const rows = [
    ["Name", draft.metadata.title],
    ["Content rating", rating],
    ["World map", world.world ? `Yes, from seed ${world.seed}` : "No"],
    ["Party", characters.map((member) => member.name).join(", ") || "Added later"],
  ];
  if (place) rows.push(["Begins in", isHiddenName(place, ["locations"]) ? "Hidden" : place]);
  $("#create-summary").replaceChildren(stats(rows, "summary"));

  const { texts, hidden } = describeIssues(warnings);
  $("#create-warnings").hidden = warnings.length === 0;
  $("#create-warning-list").replaceChildren(
    ...texts.map((text) => element("li", "warning", text)),
  );
  showMessage($("#create-hidden"), describeHidden(0, hidden));

  const isMature = MATURE_RATINGS.includes(draft.content_rating);
  $("#mature-field").hidden = !isMature;
  matureBox.disabled = !isMature;
  $("#mature-rating").textContent = rating;
  show("create");
}

async function create() {
  if (creating) return;
  creating = true;
  const draft = getDraft();
  try {
    const made = await api("POST", "/api/blueprints/apply", {
      // With the seed of the preview, which the draft only has if the player typed it.
      blueprint: { ...draft, start: { ...draft.start, ...world } },
      characters,
      confirm_mature: matureBox.checked && !matureBox.disabled,
    });
    created = true;
    forgetDraft();
    // Still locked, so a second click cannot create another while the page changes.
    location.assign(`/play/${made.slug}`);
  } catch (error) {
    creating = false;
    // Its message lists the problems, which may be secret.
    if (error.code === "invalid_blueprint") {
      throw new Error("The campaign has errors. Go back to Review and press Check.");
    }
    if (!isUnclear(error)) throw error;
    throw new Error(
      `${error.message} The campaign may still have been created, so check the campaign list before you try again.`,
    );
  }
}

handleSubmit($("#create-form"), $("#create-error"), create);

// --- Page -------------------------------------------------------------------

guardLeaving(() => !created && (hasChanged() || hasParty()));
setUpIssues(goToField);
setUpParty();
setUpPreview((choices) => {
  Object.assign(getDraft().start, choices);
  saveDraft();
});
show("start");
runAction($("#start-error"), async () => {
  [fields, rules] = await Promise.all([fetchFields(), fetchRules()]);
  const isRestored = restoreDraft();
  setUpDrafting(fields, { opened: openDraft, changed: showDrafted });
  if (isRestored) {
    openDraft();
    const note = "This is your draft from earlier in this tab. Characters are not kept.";
    showMessage(reviewStatus, note);
  }
  await setUpStart(() => {
    withdrawConsent();
    openDraft();
  });
  $("#llm-warning").hidden = (await api("GET", "/api/settings")).llm_ready;
});
