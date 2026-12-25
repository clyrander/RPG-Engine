/** Signing in, on the login page and in the setup wizard. */

import { api } from "./api.js";

/** Sign in and make sure that it lasts. Browsers drop a Secure cookie sent over plain HTTP,
 *  and the player would then be sent back to the login page without knowing why. */
export async function signIn(credentials) {
  await api("POST", "/api/auth/login", credentials);
  const { authenticated } = await api("GET", "/api/auth/status");
  if (authenticated) return;
  throw new Error(
    "The password is right, but your browser did not keep the session cookie. Without HTTPS, set RPG_COOKIE_SECURE=false in .env, restart the app and sign in again.",
  );
}
