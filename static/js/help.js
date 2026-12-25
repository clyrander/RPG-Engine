/** Places the explanations of the ? buttons from help.html beside their buttons. The browser
 *  opens and closes them itself, also by tap and keyboard. Importing this is enough. */

const GAP = 8; // pixels to the button and to the edges of the window

function place(text) {
  const button = document.querySelector(`[popovertarget="${text.id}"]`).getBoundingClientRect();
  if (button.bottom < 0 || button.top > innerHeight) {
    text.hidePopover();
    return;
  }
  const { offsetWidth: width, offsetHeight: height } = text;
  const left = Math.min(button.right - width, innerWidth - width - GAP);
  const below = button.bottom + GAP;
  const fits = below + height <= innerHeight - GAP;
  const top = fits ? below : button.top - height - GAP;
  text.style.left = `${Math.max(GAP, left)}px`;
  text.style.top = `${Math.max(GAP, top)}px`;
}

/** Follow the button. Closing instead would hide the text at once on phones, where a tap on
 *  ? also closes the keyboard, which resizes the window. */
function follow() {
  for (const text of document.querySelectorAll(".help-text:popover-open")) place(text);
}

// The first two events do not bubble, so they are caught on the way down.
document.addEventListener(
  "beforetoggle",
  (event) => {
    if (event.newState !== "open" || !event.target.matches(".help-text")) return;
    // It has a size once it is open, which is before the next frame is drawn.
    requestAnimationFrame(() => place(event.target));
  },
  true,
);
document.addEventListener("scroll", follow, true);
window.addEventListener("resize", follow);
