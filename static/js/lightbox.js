/** A portrait in full size, over the page. */

const $ = (selector) => document.querySelector(selector);
const dialog = $("#portrait-dialog");
const picture = $("#portrait-full");

export function openLightbox(name, url) {
  picture.src = url;
  picture.alt = `Portrait of ${name}`;
  $("#portrait-name").textContent = name;
  dialog.showModal();
}

$("#portrait-close").addEventListener("click", () => dialog.close());
// A click beside the picture lands on the dialog itself, which includes its backdrop.
dialog.addEventListener("click", ({ target }) => {
  if (target === dialog) dialog.close();
});
