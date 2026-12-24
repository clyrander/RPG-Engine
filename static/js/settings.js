import { api, handleSubmit, runAction, showMessage } from "./api.js";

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
const KEYS = ["openrouter_api_key", "custom_api_key", "image_api_key"];
// Keys that the server removes when their address changes.
const KEY_OWNERS = { custom_api_key: "custom provider", image_api_key: "image server" };
const DATALISTS = {
  llm: "#llm-models",
  prompt_translator: "#prompt-translator-models",
  image: "#image-models",
};
let saved = null;

/** Show only what the chosen image provider uses. Hidden fields are disabled, so they are
 *  not sent and a mistake in one cannot block saving. */
function showImageFields() {
  const provider = form.elements.image_provider.value;
  for (const node of form.querySelectorAll("[data-providers]")) {
    node.hidden = !node.dataset.providers.split(" ").includes(provider);
    for (const field of node.querySelectorAll("input, select, textarea")) {
      field.disabled = node.hidden;
    }
  }
}

/** Show which keys are stored. The server never sends the keys themselves. */
function renderKeys(settings) {
  saved = settings;
  for (const name of KEYS) {
    const { configured, last_four: lastFour } = settings[name];
    const ending = lastFour ? `, ends in ${lastFour}` : "";
    form.elements[name].placeholder = configured ? `Saved${ending}` : "Not set";
    form.querySelector(`[data-remove-key="${name}"]`).hidden = !configured;
  }
}

function render(settings) {
  for (const name of FIELDS) form.elements[name].value = settings[name];
  for (const name of KEYS) form.elements[name].value = "";
  renderKeys(settings);
  showImageFields();
}

handleSubmit(form, form.querySelector(".error"), async (values) => {
  showMessage(status, "");
  // An empty key field means "keep the saved key".
  for (const name of KEYS) if (!values[name]) delete values[name];
  const before = saved;
  const settings = await api("PATCH", "/api/settings", values);
  render(settings);
  const removed = Object.keys(KEY_OWNERS)
    .filter((name) => before[name].configured && !settings[name].configured)
    .map((name) => ` The ${KEY_OWNERS[name]}'s key was removed because its server changed.`);
  showMessage(status, `Settings saved.${removed.join("")}`);
  status.scrollIntoView({ block: "nearest" });
});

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
  button.addEventListener("click", async () => {
    const role = button.dataset.models;
    const provider = form.elements[`${role}_provider`].value;
    const label = button.textContent;
    button.disabled = true;
    button.textContent = "Loading…";
    await run(async () => {
      const list = role === "image" ? "image-models" : "models";
      const { models } = await api("GET", `/api/settings/${list}?provider=${provider}`);
      const options = models.map((model) => {
        const option = document.createElement("option");
        option.value = model;
        return option;
      });
      form.querySelector(DATALISTS[role]).replaceChildren(...options);
      showMessage(status, `Found ${models.length} models. Type in the model field to search them.`);
    });
    button.textContent = label;
    button.disabled = false;
  });
}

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
