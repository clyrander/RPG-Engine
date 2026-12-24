import { api, handleSubmit } from "./api.js";

const setupForm = document.querySelector("#setup-form");
const loginForm = document.querySelector("#login-form");

if (setupForm) {
  handleSubmit(setupForm, setupForm.querySelector(".error"), async (values) => {
    await api("POST", "/api/auth/setup", values);
    const { username, password } = values;
    await api("POST", "/api/auth/login", { username, password });
    location.assign("/");
  });
}

if (loginForm) {
  const codeField = document.querySelector("#code-field");
  handleSubmit(loginForm, loginForm.querySelector(".error"), async (values) => {
    if (!values.code) delete values.code;
    try {
      await api("POST", "/api/auth/login", values);
    } catch (error) {
      if (error.code === "totp_required") {
        codeField.hidden = false;
        codeField.querySelector("input").focus();
      }
      throw error;
    }
    location.assign("/");
  });
}
