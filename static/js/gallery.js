/** Every scene image and portrait: looking, locking, restoring and deleting. */

import { api, runAction } from "./api.js";
import { actions, button, element } from "./dom.js";
import { openLightbox } from "./lightbox.js";

const $ = (selector) => document.querySelector(selector);
const grid = $("#gallery-grid");
const filter = $("#gallery-show");
const status = $("#status");

let images = [];

const urlOf = ({ slug, type, filename }) => `/api/images/${slug}/${type}/${filename}`;

const sizeText = (bytes) =>
  bytes < 1024 * 1024
    ? `${Math.max(1, Math.round(bytes / 1024))} KB`
    : `${(bytes / 1024 / 1024).toFixed(1)} MB`;

const titleOf = (image) =>
  image.type === "scene" ? "Scene" : `Portrait of ${image.name || "an unknown character"}`;

/** Run a change, then show what there is now, also if the change was refused. */
function change(node, action) {
  node.disabled = true;
  runAction(status, async () => {
    try {
      await action();
    } finally {
      await refresh();
    }
  });
}

function control(image, text, onClick, className) {
  const label = `${text}: ${titleOf(image)} in ${image.campaign_name}`;
  const node = button(text, label, () => onClick(node), className);
  return node; // passed to onClick, which disables it while it works
}

function remove(image, node) {
  const owner =
    image.type === "scene"
      ? `A turn in "${image.campaign_name}" will lose its picture.`
      : `${image.name} in "${image.campaign_name}" will lose their portrait.`;
  const warning = image.in_use ? `This image is in use. ${owner}\n\n` : "";
  if (!confirm(`${warning}Delete this image for good?`)) return;
  change(node, () => api("DELETE", `${urlOf(image)}?detach=${image.in_use}`));
}

function restore(image, node) {
  const owner = image.type === "scene" ? "turn" : "character";
  const question =
    `Use this image for its ${owner} again? ` +
    "The current one is deleted unless it is locked.";
  if (!confirm(question)) return;
  change(node, () => api("POST", `${urlOf(image)}/restore`));
}

function unlock(image, node) {
  const discard = !image.in_use;
  if (discard && !confirm("This image is not in use. Unlock and delete it for good?")) return;
  change(node, () => api("DELETE", `${urlOf(image)}/lock?discard=${discard}`));
}

function buttonsFor(image) {
  if (image.locked) {
    if (image.in_use) return [control(image, "Unlock", (node) => unlock(image, node))];
    const again = control(image, "Restore", (node) => restore(image, node));
    again.disabled = !image.can_restore;
    if (!image.can_restore) again.title = "Its turn or character is no longer there";
    return [again, control(image, "Unlock & delete", (node) => unlock(image, node), "danger")];
  }
  const erase = control(image, "Delete", (node) => remove(image, node), "danger");
  if (!image.in_use) return [erase];
  const keep = control(image, "Lock", (node) =>
    change(node, () => api("PUT", `${urlOf(image)}/lock`)),
  );
  return [keep, erase];
}

function renderImage(image) {
  const card = element("li", image.locked ? "print print-locked" : "print");
  const title = titleOf(image);

  const picture = element("img", "");
  picture.alt = "";
  picture.loading = "lazy"; // before src is set, as there can be many
  picture.src = urlOf(image);
  const open = button("", `Show ${title} in full size`, () =>
    openLightbox(title, urlOf(image), { alt: title, prompt: image.prompt }),
  );
  open.append(picture);
  const frame = element("div", "print-frame");
  frame.append(open);

  const badges = element("p", "print-badges");
  badges.append(element("span", "badge", image.in_use ? "In use" : "Unused"));
  if (image.locked) badges.append(element("span", "badge badge-locked", "Locked"));

  const date = new Date(image.created_at).toLocaleDateString();
  card.append(
    frame,
    element("h2", "print-title", title),
    element("p", "muted small", image.campaign_name),
    element("p", "muted small", `${sizeText(image.size)} · ${date}`),
    badges,
    actions(...buttonsFor(image)),
  );
  return card;
}

function show() {
  const wanted = filter.value;
  const shown = images.filter(
    (image) =>
      wanted === "all" || (wanted === "unused" ? !image.in_use : image.type === wanted),
  );
  grid.replaceChildren(...shown.map(renderImage));
  $("#empty").hidden = shown.length > 0;
  $("#delete-unused").hidden = !images.some((image) => !image.in_use && !image.locked);
}

async function refresh() {
  images = await api("GET", "/api/images");
  show();
  $("#delete-unused").disabled = false;
}

filter.addEventListener("change", show);
$("#delete-unused").addEventListener("click", ({ target }) => {
  if (!confirm("Delete every image that is neither in use nor locked, in all campaigns?")) return;
  change(target, () => api("DELETE", "/api/images/unused"));
});

runAction(status, refresh);
