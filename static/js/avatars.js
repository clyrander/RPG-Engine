/** Portraits of characters: showing them, and choosing, painting and removing them. */

import { api, runAction } from "./api.js";
import { actions, button, element } from "./dom.js";
import { openLightbox } from "./lightbox.js";

const SIZE = 512; // pixels, for uploads

let charactersUrl = "";
let canPaint = false;
const painting = new Set(); // character ids, as new state replaces the cards
const notes = new Map(); // avatar_path -> what the server said when it was painted

/** Call before showing anyone. */
export function setUpAvatars(campaignUrl, settings) {
  charactersUrl = `${campaignUrl}/characters`;
  canPaint = settings.image_provider !== "disabled";
}

function initials(name) {
  const words = name.trim().split(/\s+/).slice(0, 2);
  return words.map((word) => [...word][0] ?? "").join("").toUpperCase();
}

/** Show a portrait in a node, or initials if there is none or it cannot be loaded. */
export function fillPortrait(node, name, path) {
  if (node.dataset.shown === `${name}|${path ?? ""}`) return;
  node.dataset.shown = `${name}|${path ?? ""}`;
  node.textContent = initials(name);
  node.setAttribute("aria-hidden", "true"); // the name is beside it
  if (!path) return;
  const url = `${charactersUrl}/${path}`;
  const image = element("img", "");
  image.alt = "";
  image.addEventListener("load", () => {
    // Someone else may be shown here by now.
    if (node.dataset.shown !== `${name}|${path}`) return;
    const open = button("", `Show the portrait of ${name}`, () => openLightbox(name, url));
    open.append(image);
    node.replaceChildren(open);
    node.removeAttribute("aria-hidden");
  });
  image.src = url;
}

export function createPortrait(name, path) {
  const node = element("div", "portrait");
  fillPortrait(node, name, path);
  return node;
}

// --- Changing them ----------------------------------------------------------

const toBlob = (canvas, type) => new Promise((resolve) => canvas.toBlob(resolve, type, 0.85));

/** Cut out a square and make it small. Drawing it anew also drops the photo's metadata,
 *  such as where it was taken. */
async function shrink(file) {
  let picture;
  try {
    picture = await createImageBitmap(file);
  } catch {
    throw new Error("This file is not a picture the browser can read.");
  }
  const side = Math.min(picture.width, picture.height);
  const canvas = element("canvas", "");
  canvas.width = canvas.height = Math.min(SIZE, side);
  // Faces are usually above the middle.
  const [left, top] = [(picture.width - side) / 2, (picture.height - side) / 4];
  const context = canvas.getContext("2d");
  context.drawImage(picture, left, top, side, side, 0, 0, canvas.width, canvas.height);
  picture.close();
  const webp = await toBlob(canvas, "image/webp");
  // Browsers that cannot write WebP make a large PNG instead.
  return webp?.type === "image/webp" ? webp : toBlob(canvas, "image/jpeg");
}

function choose(onFile) {
  const input = element("input", "");
  input.type = "file";
  input.accept = "image/png,image/jpeg,image/webp";
  input.addEventListener("change", () => input.files[0] && onFile(input.files[0]));
  input.click();
}

/** The buttons for one character's portrait, as a list of elements with any note about it.
 *  onChange runs after it has changed. */
export function portraitActions(character, errorElement, onChange) {
  const { id, name, avatar_path: path, visual_prompt: appearance } = character;
  const url = `${charactersUrl}/${id}/avatar`;
  const run = (action) => runAction(errorElement, action);

  const upload = button("Upload", `Upload a portrait of ${name}`, () =>
    choose((file) =>
      run(async () => {
        await api("PUT", url, await shrink(file));
        onChange();
      }),
    ),
  );
  const buttons = [upload];
  if (canPaint) {
    const paint = button("Paint", `Paint a portrait of ${name}`, () =>
      run(async () => {
        painting.add(id);
        paint.disabled = true;
        paint.textContent = "Painting…";
        try {
          const painted = await api("POST", url);
          if (painted.note) notes.set(painted.avatar_path, painted.note);
        } finally {
          painting.delete(id);
          onChange();
        }
      }),
    );
    paint.disabled = !appearance || painting.has(id);
    if (painting.has(id)) paint.textContent = "Painting…";
    if (!appearance) paint.title = "Describe the character under Appearance first";
    buttons.push(paint);
  }
  if (path) {
    buttons.push(
      button("Remove", `Remove the portrait of ${name}`, () =>
        run(async () => {
          await api("DELETE", url);
          onChange();
        }),
      ),
    );
  }
  const note = notes.get(path);
  return [actions(...buttons), ...(note ? [element("p", "muted small", note)] : [])];
}
