/** The provider steps of the setup wizard. They save to the same settings as the settings
 *  page. */

import { api, handleSubmit, runAction, showMessage } from "./api.js";
import { loadModels, showProviderFields, showSavedKey, whileBusy } from "./providers.js";

const $ = (selector) => document.querySelector(selector);
const llmForm = $("#llm-form");
const imageForm = $("#image-form");
const llmError = $("#llm-error");
const imageError = $("#image-error");
const llmStatus = $("#llm-status");
const imageStatus = $("#image-status");

const OLLAMA = "http://localhost:11434/v1";
const KEYS = ["openrouter_api_key", "custom_api_key", "image_api_key"];

let settings = null; // as saved on the server
let llmEdits = 0;

const showLlmFields = () => showProviderFields(llmForm, llmForm.elements.preset.value);
const showImageFields = () => showProviderFields(imageForm, imageForm.elements.image_provider.value);

function showKeys() {
  for (const form of [llmForm, imageForm]) {
    for (const name of KEYS) {
      const input = form.elements[name];
      if (!input) continue;
      input.value = "";
      showSavedKey(input, settings[name]);
      if (name === "openrouter_api_key") input.required = !settings[name].configured;
    }
  }
}

/** Fill in the forms with what is saved. */
export async function loadProviders() {
  settings = await api("GET", "/api/settings");
  const { preset, custom_base_url: address, llm_model: model } = llmForm.elements;
  const local = settings.custom_base_url === OLLAMA ? "ollama" : "custom";
  preset.value = settings.llm_provider === "custom" ? local : "openrouter";
  address.value = settings.custom_base_url;
  model.value = settings.llm_model;
  for (const name of ["image_provider", "comfyui_base_url", "image_base_url", "image_model"]) {
    imageForm.elements[name].value = settings[name];
  }
  showKeys();
  showLlmFields();
  showImageFields();
}

async function save(form) {
  const { preset, ...values } = Object.fromEntries(new FormData(form));
  if (preset) values.llm_provider = preset === "openrouter" ? "openrouter" : "custom";
  // An empty key field means "keep the saved key".
  for (const name of KEYS) if (!values[name]) delete values[name];
  settings = await api("PATCH", "/api/settings", values);
  showKeys();
}

/** The server lists the models of the saved provider, so save first. Only the model may
 *  still be missing. */
function setUpModelList(form, button, { error, status, datalist, provider, images }) {
  button.addEventListener("click", () => {
    const others = [...form.elements].filter((field) => !field.name.endsWith("_model"));
    if (!others.every((field) => field.reportValidity())) return;
    showMessage(status, "");
    runAction(error, () =>
      whileBusy(button, "Loading…", async () => {
        await save(form);
        const count = await loadModels(datalist, provider(), { images });
        showMessage(status, `Found ${count} models. Type in the model field to search them.`);
      }),
    );
  });
}

function testLlm({ currentTarget: button }) {
  if (!llmForm.reportValidity()) return;
  const edits = llmEdits;
  showMessage(llmStatus, "");
  runAction(llmError, () =>
    whileBusy(button, "Testing…", async () => {
      await save(llmForm);
      await api("POST", "/api/settings/test-llm");
      // The answer says nothing about what has been typed meanwhile.
      if (edits === llmEdits) showMessage(llmStatus, "It works. The model answered.");
    }),
  );
}

/** Connect the forms. onLlm and onImages run when their form has been saved with Next. */
export function setUpProviders({ onLlm, onImages }) {
  llmForm.elements.preset.addEventListener("change", () => {
    const { preset, custom_base_url: address, llm_model: model } = llmForm.elements;
    if (preset.value === "ollama") address.value = OLLAMA;
    else if (address.value === OLLAMA) address.value = "";
    model.value = "";
    $("#llm-models").replaceChildren();
    showLlmFields();
  });
  llmForm.addEventListener("input", () => {
    llmEdits += 1;
    showMessage(llmStatus, "");
  });
  setUpModelList(llmForm, $("#llm-load"), {
    error: llmError,
    status: llmStatus,
    datalist: $("#llm-models"),
    provider: () => settings.llm_provider,
    images: false,
  });
  $("#llm-test").addEventListener("click", testLlm);
  handleSubmit(llmForm, llmError, async () => {
    await save(llmForm);
    onLlm();
  });

  imageForm.elements.image_provider.addEventListener("change", () => {
    imageForm.elements.image_model.value = "";
    $("#image-models").replaceChildren();
    showMessage(imageStatus, "");
    showImageFields();
  });
  setUpModelList(imageForm, $("#image-load"), {
    error: imageError,
    status: imageStatus,
    datalist: $("#image-models"),
    provider: () => settings.image_provider,
    images: true,
  });
  handleSubmit(imageForm, imageError, async () => {
    await save(imageForm);
    onImages();
  });
}
