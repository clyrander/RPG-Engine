import { api, handleSubmit, runAction, showMessage } from "./api.js";

const status = document.querySelector("#status");
const form = document.querySelector("#settings-form");
const run = (action) => runAction(status, action);

const FIELDS = [
  "llm_provider",
  "llm_model",
  "prompt_translator_provider",
  "prompt_translator_model",
  "custom_base_url",
];
const KEYS = ["openrouter_api_key", "custom_api_key"];
const DATALISTS = { llm: "#llm-models", prompt_translator: "#prompt-translator-models" };
let saved = null;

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
}

handleSubmit(form, form.querySelector(".error"), async (values) => {
  showMessage(status, "");
  // An empty key field means "keep the saved key".
  for (const name of KEYS) if (!values[name]) delete values[name];
  const hadCustomKey = saved.custom_api_key.configured;
  const settings = await api("PATCH", "/api/settings", values);
  render(settings);
  const keyRemoved = hadCustomKey && !settings.custom_api_key.configured;
  showMessage(
    status,
    keyRemoved
      ? "Settings saved. The custom provider's key was removed because its server changed."
      : "Settings saved.",
  );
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
      const { models } = await api("GET", `/api/settings/models?provider=${provider}`);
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

run(async () => {
  render(await api("GET", "/api/settings"));
  form.hidden = false;
});
