/** The coin badge in the header, and the dialog for adding and removing coins. */

import { api, showMessage } from "./api.js";

const $ = (selector) => document.querySelector(selector);
const badge = $("#coins-button");
const dialog = $("#coins-dialog");
const form = $("#coins-form");
const error = $("#coins-error");

const VALUES = { pp: 1000, gp: 100, sp: 10, cp: 1 };
let held = null;

export function showCoins(coins) {
  held = coins;
  badge.textContent = coins.label;
  badge.setAttribute("aria-label", `Coins: ${coins.label}`);
  badge.hidden = false;
  for (const unit of Object.keys(VALUES)) {
    dialog.querySelector(`[data-coin="${unit}"]`).textContent = coins[unit];
  }
}

/** Connect the dialog. onChange runs after the coins have changed on the server. */
export function setUpCoins(url, onChange) {
  badge.addEventListener("click", () => {
    form.reset();
    showMessage(error, "");
    dialog.showModal();
  });
  $("#coins-close").addEventListener("click", () => dialog.close());

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const sign = Number(event.submitter.value); // 1 to add, -1 to remove
    const change = {};
    let total = 0;
    for (const [unit, value] of Object.entries(VALUES)) {
      const amount = Number(form.elements[unit].value);
      change[unit] = sign * amount;
      total += amount * value;
    }
    if (total === 0) return showMessage(error, "Enter an amount first.");
    // The server stops at zero, which would hide a typing mistake.
    if (sign < 0 && total > held.total_cp) {
      return showMessage(error, `You only have ${held.label}.`);
    }

    const buttons = form.querySelectorAll("button[value]");
    for (const button of buttons) button.disabled = true;
    showMessage(error, "");
    try {
      showCoins(await api("POST", url, change));
      form.reset();
      onChange();
    } catch (problem) {
      showMessage(error, problem.message);
    } finally {
      for (const button of buttons) button.disabled = false;
    }
  });
}
