/** The New Campaign wizard. Nothing is saved until the last step creates everything. */

import { api, handleSubmit, isUnclear, showMessage } from "./api.js";
import "./help.js";
import { hasParty, openParty, readParty, setUpParty } from "./partyform.js";
import { guardLeaving, setUpSteps } from "./wizard.js";
import { openPreview, readWorld, setUpPreview } from "./worldpreview.js";

const $ = (selector) => document.querySelector(selector);
const campaignForm = $("#campaign-form");
const partyForm = $("#party-form");
const partyError = $("#party-error");
const ownRuleset = $("#own-ruleset");

let campaign = null;
let world = null;
let unsaved = false;
let creating = false;

const show = setUpSteps((name) => {
  if (name === "world") openPreview();
});

// --- Campaign and tone ------------------------------------------------------

function showRuleset() {
  const { ruleset, system_tag: tag } = campaignForm.elements;
  const own = ruleset.value === "other";
  ownRuleset.hidden = !own;
  tag.disabled = !own;
  $("#ruleset-note").hidden = !own;
}

campaignForm.elements.ruleset.addEventListener("change", showRuleset);

handleSubmit(campaignForm, $("#campaign-error"), async (values) => {
  if (!values.display_name.trim()) throw new Error("Give the campaign a name.");
  campaign = {
    display_name: values.display_name,
    description: values.description,
    // The field for another ruleset is left out while it is disabled.
    system_tag: values.system_tag ?? values.ruleset,
    mature: campaignForm.elements.mature.checked,
  };
  show("world");
});

// --- World ------------------------------------------------------------------

handleSubmit($("#world-form"), $("#world-error"), async () => {
  world = await readWorld();
  if (!world) return;
  await openParty();
  show("party");
});

// --- Party ------------------------------------------------------------------

async function create(characters) {
  if (creating) return;
  creating = true;
  try {
    const made = await api("POST", "/api/campaigns", { ...campaign, ...world, characters });
    unsaved = false;
    // Still locked, so a second click cannot create another while the page changes.
    location.assign(`/play/${made.slug}`);
  } catch (error) {
    creating = false;
    if (!isUnclear(error)) throw error;
    throw new Error(
      `${error.message} The campaign may still have been created, so check the campaign list before you try again.`,
    );
  }
}

handleSubmit(partyForm, partyError, () => create(readParty()));

// Enter would otherwise create the campaign from a half-filled form.
partyForm.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && event.target.matches("input")) event.preventDefault();
});

$("#party-later").addEventListener("click", async () => {
  if (hasParty() && !confirm("Create the campaign without these characters?")) return;
  showMessage(partyError, "");
  try {
    await create([]);
  } catch (error) {
    showMessage(partyError, error.message);
  }
});

// --- Page -------------------------------------------------------------------

document.addEventListener("input", () => {
  unsaved = true;
});
guardLeaving(() => unsaved);
setUpPreview();
setUpParty();
showRuleset();
show("campaign");
