/** The picture below a turn: showing it, making it and waiting for it. */

import { api, isUnclear } from "./api.js";
import { button, element } from "./dom.js";

const POLL_MS = 3000;
const POLL_TIMEOUT_MS = 15_000; // for one answer, or a lost one would stop the polling
// One picture can take over fifteen minutes: five for its prompt and ten for ComfyUI.
const MAX_WAIT_MS = 20 * 60_000;
const LOADING_TEXT = "The scene is being painted…";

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
  // A lost file cannot be loaded again, only replaced.
  const text = image && (broken || !error) ? "New image" : error ? "Retry" : "Illustrate";
  keepPlace(area, () => {
    area.link.hidden = !visible;
    area.loading.hidden = !pending;
    area.loading.classList.toggle("scene-frame", !visible);
    area.errorLine.textContent = error;
    area.errorLine.hidden = !error;
    area.noteLine.textContent = image?.note ?? "";
    area.noteLine.hidden = !visible || !image.note;
    area.button.textContent = text;
    area.button.setAttribute("aria-label", `${text}: picture of this turn`);
    area.button.disabled = pending;
    area.button.hidden = !enabled;
    area.node.hidden = !(enabled || visible || pending || error);
  });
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
    error: "",
    node: element("div", "scene"),
    link: element("a", "scene-link"),
    picture: element("img", ""),
    loading: element("p", "loading", LOADING_TEXT),
    noteLine: element("p", "muted small"), // only known by the page that asked for the picture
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
    // Asked for by another tab, or by this page before it was reloaded.
    if (turn.image_pending) wait(area, turn.image ? "" : "The picture could not be made.");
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
  area.error = error;
  if (!isGone(area)) show(area);
}

/** Ask until the server is done, or for as long as a picture can reasonably take. The
 *  message is shown if the server is done but that brought no new picture. */
async function wait(area, message) {
  area.pending = true;
  area.error = "";
  const deadline = Date.now() + MAX_WAIT_MS;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    if (isGone(area)) return;
    let page;
    try {
      page = await api("GET", `${turnsUrl}?limit=1&before=${area.turnId + 1}`, undefined, {
        signal: AbortSignal.timeout(POLL_TIMEOUT_MS),
      });
    } catch (error) {
      // Cancelled means that this one answer took too long.
      if (isUnclear(error) || error.code === "cancelled") continue;
      if (error.status === 401) location.assign("/login");
      finish(area, error.message);
      return;
    }
    const turn = page.turns.find((item) => item.client_turn_id === area.id);
    if (turn?.image_pending) continue;
    const isNew = Boolean(turn?.image) && turn.image.filename !== area.image?.filename;
    if (isNew) setImage(area, turn.image);
    finish(area, isNew ? "" : message);
    return;
  }
  // If the server is still at it, Retry only starts the waiting again.
  finish(area, "The picture is taking too long. Try again in a while.");
}

async function illustrate(area) {
  if (area.pending) return;
  area.pending = true;
  area.error = "";
  show(area);
  try {
    setImage(area, await api("POST", `${turnsUrl}/${area.id}/image`));
    finish(area);
  } catch (error) {
    if (error.status === 401) location.assign("/login");
    // A proxy can give up on a long answer while the picture is still being made.
    else if (error.code === "image_in_progress" || isUnclear(error)) wait(area, error.message);
    else finish(area, error.message);
  }
}

/** Illustrate a turn that was just played, if the player wants that for every turn. */
export function illustrateNew(id) {
  const area = areas.get(id);
  if (automatic && area && !area.image && !area.error) illustrate(area);
}
