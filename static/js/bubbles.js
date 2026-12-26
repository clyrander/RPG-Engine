/** Chat bubbles. */

import { createPortrait, fillPortrait } from "./avatars.js";
import { element } from "./dom.js";

const LOADING_TEXT = "The DM is consulting the ledger…";
const PARSE_NOTES = {
  state_rejected: "The changes in this reply could not be read, so none were saved.",
  raw_text: "This reply was not in the expected format, so no changes were saved.",
};

const nameKey = (name) => name.normalize("NFKC").toLowerCase().trim().replace(/\s+/g, " ");
let sheets = new Map(); // name -> character, for everyone with a sheet

function applySheet(row) {
  const sheet = sheets.get(nameKey(row.dataset.speaker));
  if (sheet) row.dataset.class = sheet.class_name;
  else delete row.dataset.class;
  fillPortrait(row.querySelector(".portrait"), row.dataset.speaker, sheet?.avatar_path);
}

/** Give characters with a sheet their portrait and the colour of their class, also in turns
 *  already shown. */
export function showSpeakers(characters) {
  sheets = new Map(characters.map((item) => [nameKey(item.name), item]));
  document.querySelectorAll(".character").forEach(applySheet);
}

/** A steady colour per name, for characters without a sheet. */
function hueFor(name) {
  let hash = 7;
  for (const char of name.toLowerCase()) hash = (hash * 31 + char.codePointAt(0)) % 360;
  return hash;
}

function renderNarration(message) {
  const bubble = element("div", "bubble bubble-dm");
  if (message.action) bubble.append(element("p", "bubble-action", message.action));
  if (message.text) bubble.append(element("p", "bubble-text", message.text));
  return bubble;
}

function renderCharacter(message) {
  const row = element("div", "character");
  row.style.setProperty("--name-accent", `hsl(${hueFor(message.speaker)} 45% 62%)`);
  row.dataset.speaker = message.speaker;
  const bubble = element("div", "bubble bubble-character");
  bubble.append(element("p", "bubble-name", message.speaker));
  if (message.action) bubble.append(element("p", "bubble-action", message.action));
  if (message.text) bubble.append(element("p", "bubble-text", message.text));
  row.append(createPortrait(message.speaker), bubble);
  applySheet(row);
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

function renderPlayer({ kind, player_text: text }) {
  const isOoc = kind === "ooc";
  const bubble = element("div", `bubble bubble-player${isOoc ? " bubble-ooc" : ""}`);
  const name = isOoc ? "You, to the Dungeon Master" : "You";
  bubble.append(element("p", "bubble-name", name), element("p", "bubble-text", text));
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
  section.append(renderPlayer(turn));
  section.append(...turn.messages.map((message) => RENDERERS[message.type](message)));
  const note = PARSE_NOTES[turn.parse_status];
  if (note) section.append(element("p", "muted small", note));
  if (turn.note) section.append(element("p", "muted small", turn.note));
  if (turn.status === "pending") section.append(element("p", "loading", LOADING_TEXT));
  if (turn.status === "failed") section.append(renderFailure(turn, onRetry));
  return section;
}
