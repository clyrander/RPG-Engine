/** The dialog that asks before undoing a turn also discards the player's own edits. */

const $ = (selector) => document.querySelector(selector);
const dialog = $("#consent-dialog");

/** Ask, and return whether the player agreed. The label is the action, such as "Undo". */
function ask(label, warning) {
  $("#consent-title").textContent = `${label} this turn?`;
  $("#consent-warning").textContent = warning;
  $("#consent-confirm").textContent = `${label} anyway`;
  dialog.returnValue = ""; // Escape closes the dialog without setting it
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "yes"), { once: true });
  });
}

/** Run send(discardEdits), asking first if there is a warning, or afterwards if the server
 *  knows of edits this page did not. Returns false if the player said no. */
export async function sendWithConsent(label, warning, send) {
  for (;;) {
    if (warning && !(await ask(label, warning))) return false;
    try {
      await send(Boolean(warning));
      return true;
    } catch (error) {
      if (error.code !== "edits_would_be_lost") throw error;
      warning = error.message;
    }
  }
}

$("#consent-confirm").addEventListener("click", () => dialog.close("yes"));
$("#consent-cancel").addEventListener("click", () => dialog.close());
