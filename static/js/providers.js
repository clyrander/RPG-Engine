/** Fields for the LLM and image providers, on the settings page and in the setup wizard. */

import { api } from "./api.js";

/** Show whether a key is stored. The server never sends the key itself. */
export function showSavedKey(input, { configured, last_four: lastFour }) {
  const ending = lastFour ? `, ends in ${lastFour}` : "";
  input.placeholder = configured ? `Saved${ending}` : "Not set";
}

/** Offer the models of a saved provider in a datalist. Returns how many there are. */
export async function loadModels(datalist, provider, { images = false } = {}) {
  const list = images ? "image-models" : "models";
  const { models } = await api("GET", `/api/settings/${list}?provider=${provider}`);
  const options = models.map((model) => {
    const option = document.createElement("option");
    option.value = model;
    return option;
  });
  datalist.replaceChildren(...options);
  return models.length;
}

/** Lock a button and change its text while an action runs. */
export async function whileBusy(button, text, action) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = text;
  try {
    await action();
  } finally {
    button.textContent = label;
    button.disabled = false;
  }
}
