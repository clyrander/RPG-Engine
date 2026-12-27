export class ApiError extends Error {
  constructor(status, code, message, issues = []) {
    super(message);
    this.status = status;
    this.code = code;
    this.issues = issues; // the path and message of each invalid field
  }
}

/** Whether an error leaves open what the server did, unlike an answer from the app. */
export const isUnclear = (error) => error.code === "network" || error.code === "unknown";

/** Call the JSON API. A File or Blob body is sent as is; anything else as JSON. signal can
 *  give up on the answer, though the server may still finish the work. */
export async function api(method, path, body, { signal } = {}) {
  const options = { method, headers: {}, signal };
  if (body instanceof Blob) {
    options.headers["Content-Type"] = body.type || "application/octet-stream";
    options.body = body;
  } else if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(path, options);
  } catch {
    if (signal?.aborted) throw new ApiError(0, "cancelled", "Cancelled.");
    throw new ApiError(0, "network", "The server could not be reached.");
  }
  if (response.status === 204) return null;

  // A reverse proxy may answer with HTML, for example when an upload is too large.
  const data = await response.json().catch(() => null);
  if (signal?.aborted) throw new ApiError(0, "cancelled", "Cancelled.");
  if (!response.ok) {
    throw new ApiError(
      response.status,
      data?.error?.code ?? "unknown",
      data?.error?.message ?? `The request failed (${response.status}).`,
      data?.error?.issues,
    );
  }
  return data;
}

export function showMessage(element, message) {
  element.textContent = message;
  element.hidden = !message;
}

/** Run a page-level action, reporting failures in the status element. */
export async function runAction(status, action) {
  showMessage(status, "");
  try {
    await action();
  } catch (error) {
    if (error.status === 401) location.assign("/login");
    else showMessage(status, error.message);
  }
}

/** Run a form's action on submit, blocking double submits and showing errors. */
export function handleSubmit(form, errorElement, action) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button:not([type=button])");
    button.disabled = true;
    showMessage(errorElement, "");
    try {
      await action(Object.fromEntries(new FormData(form)));
    } catch (error) {
      showMessage(errorElement, error.message);
    } finally {
      button.disabled = false;
    }
  });
}
