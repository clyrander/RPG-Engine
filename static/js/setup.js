/** The setup wizard. The account is made first, and every step after it can be skipped. */

import { api, handleSubmit, runAction } from "./api.js";
import "./help.js";
import { setUpImport } from "./importer.js";
import { signIn } from "./session.js";
import { loadProviders, setUpProviders } from "./setupproviders.js";
import { clearTotp, setUpTotp, showTotpStep } from "./totp.js";
import { guardLeaving, setUpSteps } from "./wizard.js";

const $ = (selector) => document.querySelector(selector);
const accountForm = $("#account-form");
const securityError = $("#security-error");
const securityNext = $("#security-next");
const codesSaved = $("#codes-saved");

const SIGNED_IN_STEPS = ["security", "llm", "images", "summary"];
const IMAGE_PROVIDERS = { comfyui: "ComfyUI", openrouter: "OpenRouter", custom: "Custom server" };

let accountMade = false;
let codesShown = false;

const show = setUpSteps((name) => {
  // A reload then returns to the same step.
  if (name !== "account") history.replaceState(null, "", `#${name}`);
  if (name === "security") openSecurity();
  else clearTotp();
  if (name === "summary") openSummary();
});

// --- Account ----------------------------------------------------------------

handleSubmit(accountForm, $("#account-error"), async (values) => {
  const { username, password } = values;
  if (!accountMade) await api("POST", "/api/auth/setup", values);
  // If signing in fails, trying again must not create the account again.
  accountMade = true;
  await signIn({ username, password });
  await loadProviders();
  accountForm.reset();
  $("#totp-start").elements.password.value = password;
  show("security");
});

// --- Two-factor authentication ----------------------------------------------

function openSecurity() {
  codesShown = false;
  codesSaved.checked = false;
  $("#codes-saved-field").hidden = true;
  securityNext.disabled = false;
  return runAction(securityError, async () => {
    const { totp_enabled: enabled } = await api("GET", "/api/auth/status");
    showTotpStep(enabled ? null : "totp-start");
    $("#totp-on").hidden = !enabled;
    securityNext.textContent = enabled ? "Next" : "Configure later";
  });
}

setUpTotp(securityError, () => {
  codesShown = true;
  $("#codes-saved-field").hidden = false;
  securityNext.textContent = "Next";
  securityNext.disabled = true;
});
codesSaved.addEventListener("change", () => {
  securityNext.disabled = !codesSaved.checked;
});
guardLeaving(() => codesShown && !codesSaved.checked);

// --- Providers --------------------------------------------------------------

setUpProviders({ onLlm: () => show("images"), onImages: () => show("summary") });

// --- Summary ----------------------------------------------------------------

function openSummary() {
  return runAction($("#summary-status"), async () => {
    const [account, settings] = await Promise.all([
      api("GET", "/api/auth/status"),
      api("GET", "/api/settings"),
    ]);
    $("#summary-totp").textContent = account.totp_enabled ? "On" : "Off";
    $("#summary-llm").textContent = settings.llm_ready ? settings.llm_model : "Not configured";
    $("#summary-images").textContent = IMAGE_PROVIDERS[settings.image_provider] ?? "Off";
    $("#summary-warning").hidden = settings.llm_ready;
  });
}

setUpImport({
  button: $("#import-button"),
  input: $("#import-file"),
  status: $("#summary-status"),
  onImported: () => {},
});

// --- Page -------------------------------------------------------------------

runAction($("#page-error"), async () => {
  const { authenticated } = await api("GET", "/api/auth/status");
  if (!authenticated) {
    show("account");
    return;
  }
  await loadProviders();
  const step = location.hash.slice(1);
  show(SIGNED_IN_STEPS.includes(step) ? step : "security");
});
