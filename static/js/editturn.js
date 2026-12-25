/** Rewording the Dungeon Master's latest answer, in place of its bubbles. */

import { actions, button, element } from "./dom.js";

/** The messages that can be edited, with their place in the turn. Dice are the app's. */
export const editable = (turn) =>
  turn.messages
    .map((message, position) => ({ ...message, position }))
    .filter((message) => message.type !== "dice_check" && message.text);

/** Show a form instead of the turn. save gets the changed texts by place, and closes the
 *  form by showing the turn anew. */
export function openEditor(node, turn, save) {
  if (node.querySelector(".turn-editor")) return;
  const hidden = [...node.children].filter((child) => !child.hidden);
  const form = element("form", "turn-editor stack");
  const fields = editable(turn).map((message) => {
    const label = element("label", "", message.speaker === "DM" ? "Narration" : message.speaker);
    const text = element("textarea", "");
    text.value = message.text;
    text.required = true;
    text.maxLength = 20000;
    text.rows = Math.min(14, Math.max(3, Math.ceil(message.text.length / 60)));
    label.append(text);
    form.append(label);
    return { message, text };
  });

  function close() {
    form.remove();
    for (const child of hidden) child.hidden = false;
  }

  const saveButton = element("button", "primary", "Save");
  form.append(
    element("p", "muted small", "Dice, coins and everything else stay as they are."),
    actions(saveButton, button("Cancel", "Cancel editing", close)),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const changed = fields.filter(({ message, text }) => text.value.trim() !== message.text);
    if (changed.length === 0) return close();
    return save(
      Object.fromEntries(changed.map(({ message, text }) => [message.position, text.value])),
    );
  });
  for (const child of hidden) child.hidden = true;
  node.append(form);
  fields[0].text.focus();
}
