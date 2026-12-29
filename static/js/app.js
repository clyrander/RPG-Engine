import { setUpAmbience, showAmbience } from "./ambience.js";
import { api, isUnclear, runAction, showMessage } from "./api.js";
import { setUpAvatars } from "./avatars.js";
import { renderTurn, showSpeakers } from "./bubbles.js";
import { setUpCoins, showCoins } from "./coins.js";
import { setUpCombat, showCombat } from "./combat.js";
import { sendWithConsent } from "./consent.js";
import { rollDice, setUpDice } from "./dice3d.js";
import { actions, button } from "./dom.js";
import { loadDrafts, setUpDrafts } from "./drafts.js";
import { closeDrawerOverStory, setUpDrawers, showDrawerState } from "./drawers.js";
import { editable, openEditor } from "./editturn.js";
import {
  illustrateNew,
  removeScene,
  sceneFinished,
  sceneFor,
  setUpImages,
  updateScenes,
} from "./images.js";
import { showReplacedEntry } from "./journal.js";
import { setUpRest, showRest } from "./rest.js";

const $ = (selector) => document.querySelector(selector);
const story = $("#story");
const log = $("#log");
const status = $("#status");
const input = $("#player-text");
const earlier = $("#earlier");
const run = (action) => runAction(status, action);

const campaignUrl = `/api/campaigns/${location.pathname.split("/")[2]}`;
const turnsUrl = `${campaignUrl}/turns`;
const POLL_MS = 3000;

const elements = new Map(); // client_turn_id -> rendered turn
const played = new Map(); // client_turn_id -> that turn, as last shown
let oldestId = null;
let busy = false;
let stateRequests = 0;
let undoable = null; // the turn that can be undone, from the state

// One pair of buttons, moved to the turn that can be undone.
const editButton = button("Edit", "Edit the answer to this turn", () => editTurn(undoable));
const turnActions = actions(
  editButton,
  button("Undo", "Undo this turn", () => undo(undoable)),
  button("Regenerate", "Regenerate the answer to this turn", () => startRegenerating(undoable)),
);

/** Lock everything that would start or remove a turn. The text field stays usable for
 *  drafts. */
function setBusy(value) {
  busy = value;
  $("#send").disabled = value;
  $("#short-rest").disabled = value;
  $("#long-rest").disabled = value;
  for (const node of log.querySelectorAll("[data-retry]")) node.disabled = value;
  for (const node of turnActions.children) node.disabled = value;
}

/** crypto.randomUUID() is missing on plain HTTP, which LAN setups use. */
function newTurnId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

// --- Showing turns ----------------------------------------------------------

/** Add turns at the end, or the start. Turns already shown are replaced and moved. */
function showTurns(turns, { atStart = false, onRetry = retry } = {}) {
  const nodes = turns.map((turn) => {
    elements.get(turn.client_turn_id)?.remove();
    const node = renderTurn(turn, onRetry);
    if (turn.id) node.dataset.turnId = turn.id;
    if (turn.status === "complete") node.append(sceneFor(turn));
    elements.set(turn.client_turn_id, node);
    played.set(turn.client_turn_id, turn);
    return node;
  });
  if (atStart) log.prepend(...nodes);
  else log.append(...nodes);
  $("#empty").hidden = elements.size > 0;
  placeActions();
}

function removeTurn(id) {
  elements.get(id)?.remove();
  elements.delete(id);
  played.delete(id);
  removeScene(id);
  $("#empty").hidden = elements.size > 0;
}

/** Show the latest turns and remove those the server no longer has. Turns it never
 *  confirmed are kept, as they hold text the player may want to send again. */
function syncTurns(page) {
  const current = new Set(page.turns.map((turn) => turn.client_turn_id));
  const first = page.turns[0]?.id ?? 0;
  for (const [id, node] of elements) {
    if (!current.has(id) && Number(node.dataset.turnId) >= first) removeTurn(id);
  }
  showTurns(page.turns);
}

function placeActions() {
  const node = elements.get(undoable?.client_turn_id);
  if (node) {
    editButton.hidden = editable(played.get(undoable.client_turn_id)).length === 0;
    // An open editor hides them, but they may have moved to another turn since.
    turnActions.hidden = Boolean(node.querySelector(".turn-editor"));
    node.append(turnActions);
  }
  else turnActions.remove();
}

function showUndo(turn) {
  undoable = turn;
  placeActions();
}

function scrollToEnd() {
  story.scrollTop = story.scrollHeight;
}

/** Scroll to the start of a turn, so a long answer is read from the top. */
function reveal(id) {
  elements.get(id)?.scrollIntoView({ block: "start" });
}

/** Scroll to a turn from the journal. Returns false if it is not on the page. */
function showTurn(turnId) {
  const node = log.querySelector(`[data-turn-id="${turnId}"]`);
  node?.scrollIntoView({ block: "start" });
  return Boolean(node);
}

const fetchLatest = () => api("GET", `${turnsUrl}?limit=50`);
const isPending = (page) => page.turns.at(-1)?.status === "pending";

/** Wait for a turn this page is not itself waiting for, for example after a reload. */
async function waitForAnswer() {
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    let page;
    try {
      page = await fetchLatest();
    } catch (error) {
      // The server or proxy may be restarting, so keep trying.
      if (isUnclear(error)) continue;
      throw error;
    }
    if (isPending(page)) continue;
    syncTurns(page);
    reveal(page.turns.at(-1)?.client_turn_id);
    illustrateNew(page.turns.at(-1)?.client_turn_id);
    return;
  }
}

// --- State around the story -------------------------------------------------

/** Fetch and show everything around the story. Only the newest request counts, so a
 *  slow answer cannot bring back old values. */
async function refreshState() {
  const request = ++stateRequests;
  // The drafts too, as undoing or editing a turn changes them.
  const [state] = await Promise.all([api("GET", `${campaignUrl}/state`), loadDrafts()]);
  if (request !== stateRequests) return;
  showCoins(state.coins);
  // The strip takes its height from the story, which must not hide the last lines.
  const atEnd = story.scrollHeight - story.scrollTop - story.clientHeight < 2;
  showCombat(state);
  if (atEnd) scrollToEnd();
  showDrawerState(state);
  showRest(state);
  showSpeakers(state.characters);
  showUndo(state.undo);
  document.body.dataset.ambience = state.ambience ?? "";
  showAmbience(state.ambience);
}

// --- Playing ----------------------------------------------------------------

/** Put text back in the text field, before anything typed there meanwhile. */
function returnText(text, kind) {
  input.value = [text, input.value].filter(Boolean).join("\n");
  setOoc(kind === "ooc");
}

/** After an error, ask the server what happened: a proxy can give up on a long
 *  answer while the turn is still being played. onRetry is for an unknown outcome, and
 *  onUnsaved runs if the server never saved the turn. */
async function recover(turn, error, { onRetry, onUnsaved }) {
  if (error.status === 401) throw error;
  let page;
  try {
    page = await fetchLatest();
  } catch {
    // Unknown outcome. Retrying is safe, as the same turn id is never played twice.
    showTurns([{ ...turn, status: "failed", error: error.message }], { onRetry });
    return;
  }
  syncTurns(page);
  const saved = page.turns.find((item) => item.client_turn_id === turn.client_turn_id);
  if (!saved) {
    removeTurn(turn.client_turn_id);
    onUnsaved?.();
  }
  if (!saved || (saved.status === "failed" && saved.error !== error.message)) {
    showMessage(status, error.message);
  }
  if (isPending(page)) await waitForAnswer();
}

const pendingTurn = (id, text, kind) => ({
  client_turn_id: id,
  player_text: text,
  kind,
  status: "pending",
  messages: [],
});

/** Play a turn. send asks the server for it, and resend repeats that if the outcome is
 *  unknown. */
function playTurn(id, text, kind, { send, resend, onUnsaved }) {
  setBusy(true);
  return run(async () => {
    const turn = pendingTurn(id, text, kind);
    // Another turn may be the latest soon; refreshState brings the buttons back.
    showUndo(null);
    showTurns([turn]);
    scrollToEnd();
    try {
      const answered = await send();
      await rollDice(answered);
      showTurns([answered]);
    } catch (error) {
      await recover(turn, error, { onRetry: resend, onUnsaved });
    } finally {
      setBusy(false);
    }
    reveal(id);
    illustrateNew(id);
    await refreshState();
  });
}

function play(id, text, kind = "play") {
  return playTurn(id, text, kind, {
    send: () => api("POST", turnsUrl, { client_turn_id: id, text, ooc: kind === "ooc" }),
    resend: retry,
    onUnsaved: () => returnText(text, kind),
  });
}

/** Also right for a rest that failed, as the server knows that the turn is one. */
function retry(turn) {
  if (!busy) play(turn.client_turn_id, turn.player_text, turn.kind);
}

const REST_TEXTS = { short_rest: "We take a short rest.", long_rest: "We take a long rest." };

function takeRest(choices, id = newTurnId()) {
  if (busy) return;
  closeDrawerOverStory();
  playTurn(id, REST_TEXTS[choices.kind], choices.kind, {
    send: () => api("POST", `${campaignUrl}/rest`, { client_turn_id: id, ...choices }),
    resend: () => takeRest(choices, id),
  });
}

// --- Undoing and regenerating -----------------------------------------------

/** After a failed undo, show what the server has. Returns whether the turn was undone, as
 *  an earlier request can have worked although its answer was lost. */
async function recoverUndo(id, error) {
  if (error.status === 401) throw error;
  const page = await fetchLatest();
  syncTurns(page);
  const gone = !page.turns.some((turn) => turn.client_turn_id === id);
  // During a turn, it is gone because another tab is regenerating it.
  const undone = gone && error.code !== "turn_in_progress";
  if (!undone) showMessage(status, error.message);
  if (isPending(page)) await waitForAnswer();
  return undone;
}

function undo({ client_turn_id: id, warning }) {
  if (busy) return;
  const { player_text: text, kind } = played.get(id);
  setBusy(true);
  run(async () => {
    try {
      let undone;
      try {
        undone = await sendWithConsent("Undo", warning, (discardEdits) =>
          api("POST", `${turnsUrl}/${id}/undo`, { discard_edits: discardEdits }),
        );
      } catch (error) {
        undone = await recoverUndo(id, error);
      }
      if (undone) {
        removeTurn(id);
        // A rest was chosen with a button, not written.
        if (kind === "play" || kind === "ooc") returnText(text, kind);
        // Not on phones, where it would open the keyboard over the story.
        if (matchMedia("(pointer: fine)").matches) input.focus();
      }
    } finally {
      setBusy(false);
    }
    await refreshState();
  });
}

/** Replace a turn with a new one. Retrying after an unknown outcome repeats this with the
 *  same new turn, as playing it instead could add a turn without replacing the old one. */
function regenerate(id, turn, warning) {
  if (busy) return;
  const newId = turn.client_turn_id;

  async function send(discardEdits) {
    const old = elements.get(id);
    if (old) old.hidden = true;
    showUndo(null);
    showTurns([turn]);
    scrollToEnd();
    try {
      const body = { client_turn_id: newId, discard_edits: discardEdits };
      const answered = await api("POST", `${turnsUrl}/${id}/regenerate`, body);
      await rollDice(answered);
      removeTurn(id);
      showTurns([answered]);
    } catch (error) {
      if (old) old.hidden = false;
      if (error.code === "edits_would_be_lost") {
        removeTurn(newId);
        throw error;
      }
      await recover(turn, error, { onRetry: () => regenerate(id, turn, null) });
    }
  }

  setBusy(true);
  run(async () => {
    let sent;
    try {
      sent = await sendWithConsent("Regenerate", warning, send);
    } finally {
      setBusy(false);
    }
    if (sent) {
      reveal(newId);
      illustrateNew(newId);
    }
    await refreshState();
    if (sent) await showReplacedEntry(Number(elements.get(newId)?.dataset.turnId));
  });
}

/** Each click gets one new turn id, which every resend of it reuses. */
function startRegenerating({ client_turn_id: id, warning }) {
  const { player_text: text, kind } = played.get(id);
  regenerate(id, pendingTurn(newTurnId(), text, kind), warning);
}

/** Reword the latest answer. It keeps its place, as failed turns may come after it. */
function editTurn({ client_turn_id: id }) {
  if (busy) return;
  openEditor(elements.get(id), played.get(id), (messages) => {
    if (busy) return;
    setBusy(true);
    run(async () => {
      try {
        const turn = await api("PATCH", `${turnsUrl}/${id}`, { messages });
        const next = elements.get(id).nextSibling;
        showTurns([turn]);
        if (next) log.insertBefore(elements.get(id), next);
      } finally {
        setBusy(false);
      }
      await refreshState();
    });
  });
}

// --- Sending ----------------------------------------------------------------

const OOC_COMMAND = /^\/ooc(\s+|$)/i;
let ooc = false;

/** Whether what is written is for the Dungeon Master instead of the story. */
function setOoc(value) {
  ooc = value;
  $("#ooc-toggle").setAttribute("aria-pressed", value);
  $("#composer").classList.toggle("composer-ooc", value);
  input.placeholder = value ? "What should the Dungeon Master know?" : "What do you do?";
}

$("#ooc-toggle").addEventListener("click", () => {
  setOoc(!ooc);
  input.focus();
});

$("#composer").addEventListener("submit", (event) => {
  event.preventDefault();
  const written = input.value.trim();
  const text = written.replace(OOC_COMMAND, "");
  if (busy || !written) return;
  const isOoc = ooc || OOC_COMMAND.test(written);
  if (!text) {
    // Only the command, so what follows is out of character.
    input.value = "";
    setOoc(true);
    return;
  }
  input.value = "";
  setOoc(false);
  play(newTurnId(), text, isOoc ? "ooc" : "play");
});

// Enter sends where there is a real keyboard; Shift+Enter makes a new line.
input.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  if (!matchMedia("(pointer: fine)").matches) return;
  event.preventDefault();
  if (!busy) $("#composer").requestSubmit();
});

/** What the player did in a draft's turn, if that turn is on the page. */
function draftTitle({ client_turn_id: id, turn_id }) {
  const text = played.get(id)?.player_text ?? "";
  if (!text) return `Turn ${turn_id}`;
  return text.length > 60 ? `${text.slice(0, 60)}…` : text;
}

// --- Page -------------------------------------------------------------------

function setOldest(page) {
  oldestId = page.turns[0]?.id ?? oldestId;
  earlier.hidden = !page.has_more;
}

earlier.addEventListener("click", () =>
  run(async () => {
    earlier.disabled = true;
    try {
      const page = await api("GET", `${turnsUrl}?limit=50&before=${oldestId}`);
      // Keep the turns being read in place while older ones appear above.
      const fromEnd = story.scrollHeight - story.scrollTop;
      showTurns(page.turns, { atStart: true });
      setOldest(page);
      story.scrollTop = story.scrollHeight - fromEnd;
    } finally {
      earlier.disabled = false;
    }
  }),
);

/** Safari on iOS lays the keyboard over the page without changing 100dvh, so follow the
 *  visible height instead. Pinch zoom also changes it and must not resize the page. */
function fitVisibleHeight() {
  const { height, scale } = window.visualViewport;
  if (Math.abs(scale - 1) > 0.01) return;
  document.documentElement.style.setProperty("--visible-height", `${height}px`);
  // Safari may have scrolled the page to reach the text field.
  window.scrollTo(0, 0);
}

if (window.visualViewport) {
  window.visualViewport.addEventListener("resize", fitVisibleHeight);
  fitVisibleHeight();
}

setUpCoins(`${campaignUrl}/coins`, () => run(refreshState));
setUpCombat((path, body) =>
  run(async () => {
    await api("POST", `${campaignUrl}/combat${path}`, body);
    await refreshState();
  }),
);
setUpDrawers(campaignUrl, { onChange: () => run(refreshState), showTurn });

setUpRest(takeRest);
setUpDice();
// Sound is an extra, so the page works on without it.
setUpAmbience().catch(() => {});

$("#log-md").href = `${campaignUrl}/log?format=md`;
$("#log-json").href = `${campaignUrl}/log?format=json`;

run(async () => {
  // Send stays locked if loading fails.
  setBusy(true);
  const [campaign, settings, page] = await Promise.all([
    api("GET", campaignUrl),
    api("GET", "/api/settings"),
    fetchLatest(),
  ]);
  setUpImages(campaignUrl, settings);
  setUpDrafts(campaignUrl, {
    onChange: updateScenes,
    onFinished: sceneFinished,
    titleOf: draftTitle,
  });
  // Before the turns are shown, as they show what is waiting for them.
  await loadDrafts();
  setUpAvatars(campaignUrl, settings);
  $("#llm-warning").hidden = settings.llm_ready;
  $("#campaign-name").textContent = campaign.display_name;
  $("#campaign-name").title = campaign.display_name; // the header may cut it short
  document.title = `${campaign.display_name} · RPG Engine`;
  showTurns(page.turns);
  setOldest(page);
  scrollToEnd();
  // After the turns, so the state is never older than the story shown.
  await refreshState();
  const pending = isPending(page);
  if (pending) await waitForAnswer();
  // Unlock only once: a new turn may start while the state is fetched below.
  setBusy(false);
  if (pending) await refreshState();
});
