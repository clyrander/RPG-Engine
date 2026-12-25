/** Importing a campaign from a zip file. */

import { api, runAction, showMessage } from "./api.js";

/** Let a button choose and import a file. onImported gets the new campaign, and runs before
 *  the result is shown in the status element. */
export function setUpImport({ button, input, status, onImported }) {
  button.addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    const [file] = input.files;
    input.value = "";
    if (!file) return;
    runAction(status, async () => {
      button.disabled = true;
      showMessage(status, `Importing ${file.name}…`);
      try {
        const campaign = await api("POST", "/api/campaigns/import", file);
        await onImported(campaign);
        const notice = campaign.mature_turned_off
          ? " It had mature content on, which is now off. Turn it on again under Edit."
          : "";
        showMessage(status, `Imported "${campaign.display_name}" as ${campaign.slug}.${notice}`);
      } finally {
        button.disabled = false;
      }
    });
  });
}
