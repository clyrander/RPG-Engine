/** Moving between the steps of a wizard. Each step has data-step, its mark in the progress
 *  list has data-progress with the steps it covers, and a button with data-go goes to the
 *  step it names. */

/** Connect the steps and return the function that shows one. onShow gets its name. */
export function setUpSteps(onShow = () => {}) {
  function show(name) {
    for (const step of document.querySelectorAll("[data-step]")) {
      step.hidden = step.dataset.step !== name;
    }
    for (const mark of document.querySelectorAll("[data-progress]")) {
      const current = mark.dataset.progress.split(" ").includes(name);
      if (current) mark.setAttribute("aria-current", "step");
      else mark.removeAttribute("aria-current");
    }
    // The button that was pressed is hidden now, so move on to what is new.
    document.querySelector(`[data-step="${name}"] h2`).focus({ preventScroll: true });
    window.scrollTo(0, 0);
    onShow(name);
  }

  for (const button of document.querySelectorAll("[data-go]")) {
    button.addEventListener("click", () => show(button.dataset.go));
  }
  return show;
}

/** Let the browser ask before the page is left while something would be lost. */
export function guardLeaving(wouldLose) {
  window.addEventListener("beforeunload", (event) => {
    if (wouldLose()) event.preventDefault();
  });
}
