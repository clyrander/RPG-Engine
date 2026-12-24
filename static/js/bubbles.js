/** Chat bubbles. textContent only: LLM replies and imported campaigns are untrusted. */

const LOADING_TEXT = "The DM is consulting the ledger…";
const PARSE_NOTES = {
  state_rejected: "The changes in this reply could not be read, so none were saved.",
  raw_text: "This reply was not in the expected format, so no changes were saved.",
};

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/** A steady colour per name, until characters have classes in Phase 3. */
function hueFor(name) {
  let hash = 7;
  for (const char of name.toLowerCase()) hash = (hash * 31 + char.codePointAt(0)) % 360;
  return hash;
}

function initials(name) {
  const words = name.trim().split(/\s+/).slice(0, 2);
  return words.map((word) => [...word][0] ?? "").join("").toUpperCase();
}

function renderNarration(message) {
  const bubble = element("div", "bubble bubble-dm");
  if (message.action) bubble.append(element("p", "bubble-action", message.action));
  if (message.text) bubble.append(element("p", "bubble-text", message.text));
  return bubble;
}

function renderCharacter(message) {
  const row = element("div", "character");
  row.style.setProperty("--accent", `hsl(${hueFor(message.speaker)} 45% 62%)`);
  const portrait = element("div", "portrait", initials(message.speaker));
  portrait.setAttribute("aria-hidden", "true");
  const bubble = element("div", "bubble bubble-character");
  bubble.append(element("p", "bubble-name", message.speaker));
  if (message.action) bubble.append(element("p", "bubble-action", message.action));
  if (message.text) bubble.append(element("p", "bubble-text", message.text));
  row.append(portrait, bubble);
  return row;
}

function renderDiceCheck(message) {
  const who = message.speaker === "DM" ? "" : `${message.speaker}: `;
  return element("p", "dice-check", `${who}${message.text || message.action}`);
}

const RENDERERS = {
  narration: renderNarration,
  character: renderCharacter,
  dice_check: renderDiceCheck,
};

function renderPlayer(text) {
  const bubble = element("div", "bubble bubble-player");
  bubble.append(element("p", "bubble-name", "You"), element("p", "bubble-text", text));
  return bubble;
}

function renderFailure(turn, onRetry) {
  const card = element("div", "turn-failed");
  const button = element("button", "", "Retry");
  button.type = "button";
  button.dataset.retry = "";
  button.addEventListener("click", () => onRetry(turn));
  card.append(element("p", "error", turn.error ?? "This turn failed."), button);
  return card;
}

/** Render one turn: the player's text and then the answer, a loading line or an error. */
export function renderTurn(turn, onRetry) {
  const section = element("section", "turn");
  section.append(renderPlayer(turn.player_text));
  section.append(...turn.messages.map((message) => RENDERERS[message.type](message)));
  const note = PARSE_NOTES[turn.parse_status];
  if (note) section.append(element("p", "muted small", note));
  if (turn.status === "pending") section.append(element("p", "loading", LOADING_TEXT));
  if (turn.status === "failed") section.append(renderFailure(turn, onRetry));
  return section;
}
