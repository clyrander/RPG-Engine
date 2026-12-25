/** The summary of the older story, above the journal. The player can correct it. */

import { api, handleSubmit } from "./api.js";

const $ = (selector) => document.querySelector(selector);
const form = $("#summary-form");
const text = form.elements.text;

let url = "";
let shown = ""; // as last seen from the server

/** Fetch the summary. What is being typed is left alone. */
export async function loadSummary() {
  const summary = await api("GET", url);
  $("#summary").hidden = !summary.text;
  if (text.value === shown) text.value = summary.text;
  shown = summary.text;
}

export function setUpSummary(campaignUrl) {
  url = `${campaignUrl}/summary`;
  handleSubmit(form, $("#drawer-error"), async (values) => {
    const saved = await api("PATCH", url, values);
    shown = saved.text;
    if (text.value === values.text) text.value = saved.text;
  });
}
