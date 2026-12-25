/** The login page. */

import { handleSubmit } from "./api.js";
import { signIn } from "./session.js";

const loginForm = document.querySelector("#login-form");
const codeField = document.querySelector("#code-field");

handleSubmit(loginForm, loginForm.querySelector(".error"), async (values) => {
  if (!values.code) delete values.code;
  try {
    await signIn(values);
  } catch (error) {
    if (error.code === "totp_required") {
      codeField.hidden = false;
      codeField.querySelector("input").focus();
    }
    throw error;
  }
  location.assign("/");
});
