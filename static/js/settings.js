import { api, handleSubmit, runAction, showMessage } from "./api.js";
import { loadModels, showProviderFields, showSavedKey, whileBusy } from "./providers.js";

const status = document.querySelector("#status");
const form = document.querySelector("#settings-form");
const run = (action) => runAction(status, action);

const FIELDS = [
  "llm_provider",
  "llm_model",
  "prompt_translator_provider",
  "prompt_translator_model",
  "prompt_translator_instructions",
  "custom_base_url",
  "image_provider",
  "image_mode",
  "image_model",
  "image_size",
  "image_prompt_prefix",
  "image_negative_prompt",
  "image_base_url",
  "comfyui_base_url",
  "comfyui_workflow",
];
// Empty means not set.
const NUMBERS = [
  "context_tokens",
  "turn_temperature",
  "turn_top_p",
  "turn_max_tokens",
  "plan_temperature",
  "plan_top_p",
  "plan_max_tokens",
  "summary_temperature",
  "summary_top_p",
  "summary_max_tokens",
  "draft_temperature",
  "draft_top_p",
  "draft_max_tokens",
  "image_prompt_temperature",
  "image_prompt_top_p",
  "image_prompt_max_tokens",
];
const CHECKBOXES = ["ollama_unload", "custom_json_mode", "correct_replies"];
const KEYS = ["openrouter_api_key", "custom_api_key", "image_api_key"];
// What the connection test depends on.
const LLM_FIELDS = ["llm_provider", "llm_model", "custom_base_url"];
const LLM_KEYS = ["openrouter_api_key", "custom_api_key"];
// Keys that the server removes when their address changes.
const KEY_OWNERS = { custom_api_key: "custom provider", image_api_key: "image server" };
const DATALISTS = {
  llm: "#llm-models",
  prompt_translator: "#prompt-translator-models",
  image: "#image-models",
};
let saved = null;

const showImageFields = () => showProviderFields(form, form.elements.image_provider.value);

/** Show which keys are stored. */
function renderKeys(settings) {
  saved = settings;
  for (const name of KEYS) {
    showSavedKey(form.elements[name], settings[name]);
    form.querySelector(`[data-remove-key="${name}"]`).hidden = !settings[name].configured;
  }
}

function render(settings) {
  for (const name of FIELDS) form.elements[name].value = settings[name];
  for (const name of NUMBERS) form.elements[name].value = settings[name] ?? "";
  for (const name of CHECKBOXES) form.elements[name].checked = settings[name];
  for (const name of KEYS) form.elements[name].value = "";
  renderKeys(settings);
  showImageFields();
}

handleSubmit(form, form.querySelector(".error"), async (values) => {
  showMessage(status, "");
  // An empty key field means "keep the saved key".
  for (const name of KEYS) if (!values[name]) delete values[name];
  for (const name of NUMBERS) values[name] = values[name] ? Number(values[name]) : null;
  // A form leaves out checkboxes that are not checked.
  for (const name of CHECKBOXES) {
    const box = form.elements[name];
    if (!box.disabled) values[name] = box.checked;
  }
  const before = saved;
  const settings = await api("PATCH", "/api/settings", values);
  render(settings);
  const removed = Object.keys(KEY_OWNERS)
    .filter((name) => before[name].configured && !settings[name].configured)
    .map((name) => ` The ${KEY_OWNERS[name]}'s key was removed because its server changed.`);
  showMessage(status, `Settings saved.${removed.join("")}`);
  status.scrollIntoView({ block: "nearest" });
});

// A browser cannot point at an invalid field in a closed section, so Save would seem dead.
// The event does not bubble, so it is caught on its way down.
form.addEventListener(
  "invalid",
  ({ target }) => {
    const section = target.closest("details");
    if (section) section.open = true;
  },
  true,
);

for (const button of form.querySelectorAll("[data-remove-key]")) {
  button.addEventListener("click", () => {
    if (!confirm("Remove the saved API key?")) return;
    run(async () => {
      // Only the key display is refreshed, so unsaved edits stay in the form.
      renderKeys(await api("PATCH", "/api/settings", { [button.dataset.removeKey]: null }));
      showMessage(status, "API key removed.");
    });
  });
}

for (const button of form.querySelectorAll("[data-models]")) {
  button.addEventListener("click", () => {
    const role = button.dataset.models;
    const provider = form.elements[`${role}_provider`].value;
    const datalist = form.querySelector(DATALISTS[role]);
    run(() =>
      whileBusy(button, "Loading…", async () => {
        const count = await loadModels(datalist, provider, { images: role === "image" });
        showMessage(status, `Found ${count} models. Type in the model field to search them.`);
      }),
    );
  });
}

/** Whether the form differs from the saved settings that the test uses. */
function hasLlmEdits() {
  const { elements } = form;
  return (
    LLM_FIELDS.some((name) => elements[name].value.trim() !== saved[name]) ||
    LLM_KEYS.some((name) => elements[name].value) ||
    elements.custom_json_mode.checked !== saved.custom_json_mode
  );
}

form.querySelector("#llm-test").addEventListener("click", ({ currentTarget: button }) => {
  // Unlike in the setup wizard, saving here would also save unrelated edits.
  if (hasLlmEdits()) {
    showMessage(status, "Save your changes first. The test uses the saved settings.");
    return;
  }
  run(() =>
    whileBusy(button, "Testing…", async () => {
      await api("POST", "/api/settings/test-llm");
      showMessage(status, "It works. The saved model answered.");
    }),
  );
});

for (const role of Object.keys(DATALISTS)) {
  form.elements[`${role}_provider`].addEventListener("change", () => {
    form.querySelector(DATALISTS[role]).replaceChildren();
  });
}

form.elements.image_provider.addEventListener("change", showImageFields);

run(async () => {
  render(await api("GET", "/api/settings"));
  form.hidden = false;
});
