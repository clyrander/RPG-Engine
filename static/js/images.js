/** The picture below a turn: showing it, drafting its prompt and waiting for it. */

import { api, isUnclear } from "./api.js";
import { createDraft, draftOf, loadDrafts, openReview } from "./drafts.js";
import { button, element } from "./dom.js";

const POLL_MS = 3000;
const POLL_TIMEOUT_MS = 15_000; // for one answer, or a lost one would stop the polling
// A prompt can take ten minutes: five for the scene brief and five for the translator.
const MAX_WAIT_MS = 20 * 60_000;
const WRITING_TEXT = "Writing the image prompt…";
const QUEUED_TEXT = "Queued for painting…";
const LOADING_TEXT = "The scene is being illustrated…";
const REVIEW_TEXT = "The image prompt is waiting for your review.";

const areas = new Map(); // client_turn_id -> the area below that turn
let turnsUrl = "";
let imagesUrl = "";
let enabled = false;
let automatic = false;

/** Call before showing turns. Pictures already made are shown even if images are off. */
export function setUpImages(campaignUrl, settings) {
  turnsUrl = `${campaignUrl}/turns`;
  imagesUrl = `${campaignUrl}/scene-images`;
  enabled = settings.image_provider !== "disabled";
  automatic = enabled && settings.image_mode === "automatic";
}

// --- Showing ----------------------------------------------------------------

/** Change an area without moving what is being read below it. */
function keepPlace(area, change) {
  const story = area.node.closest(".story");
  const isAbove =
    story && area.node.getBoundingClientRect().top < story.getBoundingClientRect().top;
  const fromEnd = isAbove ? story.scrollHeight - story.scrollTop : 0;
  change();
  if (isAbove) story.scrollTop = story.scrollHeight - fromEnd;
}

function show(area) {
  const { image, broken, pending, error } = area;
  const visible = Boolean(image) && !broken;
  const draft = enabled ? draftOf(area.id) : undefined;
  const queued = draft?.status === "queued";
  const waiting = draft?.status === "draft";
  const busy = pending || queued;
  // A lost file cannot be loaded again, only replaced.
  const retry = image && (broken || !error) ? "New image" : error ? "Retry" : "Illustrate";
  const text = draft ? "Review prompt" : retry;
  const note = waiting ? [REVIEW_TEXT, draft.note].filter(Boolean).join(" ") : "";
  keepPlace(area, () => {
    area.link.hidden = !visible;
    area.loading.hidden = !busy;
    area.loading.textContent = queued ? QUEUED_TEXT : area.writing ? WRITING_TEXT : LOADING_TEXT;
    area.loading.classList.toggle("scene-frame", !visible && !area.writing);
    area.errorLine.textContent = error;
    area.errorLine.hidden = !error;
    area.noteLine.textContent = note;
    area.noteLine.hidden = !waiting;
    area.button.textContent = text;
    area.button.setAttribute("aria-label", `${text}: picture of this turn`);
    area.button.disabled = pending && !draft;
    area.button.hidden = !enabled;
    area.node.hidden = !(enabled || visible || busy || error);
  });
}

/** Call when the drafts have changed. */
export function updateScenes() {
  for (const area of areas.values()) show(area);
}

function setImage(area, image) {
  if (image?.filename === area.image?.filename) return;
  area.image = image;
  area.broken = false;
  area.error = "";
  if (!image) return;
  const url = `${imagesUrl}/${image.filename}`;
  // Holds the space until the picture has loaded, so the story does not jump.
  area.link.classList.add("scene-frame");
  area.link.href = url;
  area.picture.alt = image.prompt;
  area.picture.src = url;
}

function createArea(turn) {
  const area = {
    id: turn.client_turn_id,
    turnId: turn.id,
    image: null,
    broken: false,
    pending: false,
    writing: false,
    error: "",
    node: element("div", "scene"),
    link: element("a", "scene-link"),
    picture: element("img", ""),
    loading: element("p", "loading", LOADING_TEXT),
    noteLine: element("p", "muted small"),
    errorLine: element("p", "error"),
    button: button("Illustrate", "", () => illustrate(area)),
  };
  area.link.target = "_blank";
  area.link.title = "Open in full size";
  area.link.append(area.picture);
  area.picture.loading = "lazy"; // before src is set, as a story can have many pictures
  area.picture.addEventListener("load", () =>
    keepPlace(area, () => area.link.classList.remove("scene-frame")),
  );
  area.picture.addEventListener("error", () => {
    area.broken = true;
    area.error = area.error || "The picture could not be loaded.";
    show(area);
  });
  area.node.append(area.link, area.loading, area.noteLine, area.errorLine, area.button);
  return area;
}

/** The area for a completed turn. A turn that is shown again keeps its area, so a picture
 *  being made is not forgotten. */
export function sceneFor(turn) {
  let area = areas.get(turn.client_turn_id);
  if (!area) {
    area = createArea(turn);
    areas.set(area.id, area);
  }
  if (!area.pending) {
    setImage(area, turn.image);
    // Asked for by another tab, or by this page before it was reloaded. Queued ones are
    // followed by drafts.js.
    if (turn.image_pending && draftOf(area.id)?.status !== "queued") {
      wait(area, turn.image ? "" : "The picture could not be made.");
    }
  }
  show(area);
  return area.node;
}

export function removeScene(id) {
  areas.delete(id);
}

// --- Making -----------------------------------------------------------------

const isGone = (area) => areas.get(area.id) !== area;

function finish(area, error = "") {
  area.pending = false;
  area.writing = false;
  // With a draft, that says how it went.
  area.error = draftOf(area.id) ? "" : error;
  if (!isGone(area)) show(area);
}

/** The turn of an area as the server has it now. */
async function fetchTurn(area) {
  const url = `${turnsUrl}?limit=1&before=${area.turnId + 1}`;
  const signal = AbortSignal.timeout(POLL_TIMEOUT_MS);
  const page = await api("GET", url, undefined, { signal });
  return page.turns.find((item) => item.client_turn_id === area.id);
}

/** Ask until the server is done, or for as long as a picture can reasonably take. The
 *  message is shown if the server is done but that brought no new picture or draft. */
async function wait(area, message) {
  area.pending = true;
  area.error = "";
  const deadline = Date.now() + MAX_WAIT_MS;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    if (isGone(area)) return;
    let turn;
    try {
      turn = await fetchTurn(area);
      if (turn?.image_pending) continue;
      await loadDrafts();
    } catch (error) {
      // Cancelled means that this one answer took too long.
      if (isUnclear(error) || error.code === "cancelled") continue;
      if (error.status === 401) location.assign("/login");
      finish(area, error.message);
      return;
    }
    const isNew = Boolean(turn?.image) && turn.image.filename !== area.image?.filename;
    if (isNew) setImage(area, turn.image);
    finish(area, isNew ? "" : message);
    return;
  }
  // If the server is still at it, Retry only starts the waiting again.
  finish(area, "The picture is taking too long. Try again in a while.");
}

/** Show the picture of a draft that has left the queue, if it was painted. */
export async function sceneFinished(draft) {
  const area = areas.get(draft.client_turn_id);
  if (!area) return;
  try {
    const turn = await fetchTurn(area);
    if (turn?.image) setImage(area, turn.image);
  } catch {
    area.error = "The picture could not be fetched. Reload the page to see it.";
  }
  if (!isGone(area)) show(area);
}

/** Draft a prompt, or open the one there is. Nothing is painted from here. */
async function illustrate(area, options) {
  if (draftOf(area.id)) return openReview(area.id);
  if (area.pending) return;
  area.pending = true;
  area.writing = true;
  area.error = "";
  show(area);
  try {
    await createDraft(area.id, options);
    finish(area);
  } catch (error) {
    if (error.status === 401) location.assign("/login");
    // A proxy can give up on a long answer while the prompt is still being written.
    else if (error.code === "image_in_progress" || isUnclear(error)) wait(area, error.message);
    else finish(area, error.message);
  }
}

/** Draft a prompt for a turn that was just played, if the player wants that for every
 *  turn. */
export function illustrateNew(id) {
  const area = areas.get(id);
  if (automatic && area && !area.image && !area.error && !draftOf(id)) {
    illustrate(area, { automatic: true });
  }
}
