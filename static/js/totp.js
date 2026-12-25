/** Turning on two-factor authentication, with the steps in totp_steps.html. */

import { api, handleSubmit } from "./api.js";

const $ = (selector) => document.querySelector(selector);

/** Show one step and hide the others. Without an id, all are hidden. */
export function showTotpStep(id = null) {
  for (const step of document.querySelectorAll("[data-totp]")) step.hidden = step.id !== id;
}

/** Remove everything secret from the page. */
export function clearTotp() {
  for (const form of document.querySelectorAll("form[data-totp]")) form.reset();
  $("#totp-qr").removeAttribute("src");
  $("#totp-secret").textContent = "";
  $("#totp-code-list").textContent = "";
}

/** Connect the steps. Errors are shown in the given element, and onEnabled runs when the
 *  recovery codes are shown. */
export function setUpTotp(error, onEnabled = () => {}) {
  handleSubmit($("#totp-start"), error, async (values) => {
    const { secret, qr_svg: qr } = await api("POST", "/api/auth/totp/setup", values);
    $("#totp-qr").src = qr;
    $("#totp-secret").textContent = secret;
    showTotpStep("totp-confirm");
  });

  handleSubmit($("#totp-confirm"), error, async (values) => {
    const { recovery_codes: codes } = await api("POST", "/api/auth/totp/confirm", values);
    $("#totp-code-list").textContent = codes.join("\n");
    showTotpStep("totp-codes");
    onEnabled();
  });
}
