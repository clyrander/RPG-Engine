/** Small helpers for building elements. textContent only: LLM replies and imported
 *  campaigns are untrusted. */

export function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/** A button for one entry in a list. The label says which entry it belongs to. */
export function button(text, label, onClick, className = "") {
  const node = element("button", className, text);
  node.type = "button";
  node.setAttribute("aria-label", label);
  node.addEventListener("click", onClick);
  return node;
}

/** A list of [label, value] pairs. */
export function stats(pairs, className = "stats") {
  const list = element("dl", className);
  for (const [label, value] of pairs) {
    const pair = element("div", "");
    pair.append(element("dt", "", label), element("dd", "", value));
    list.append(pair);
  }
  return list;
}

export function actions(...buttons) {
  const row = element("div", "actions");
  row.append(...buttons);
  return row;
}
