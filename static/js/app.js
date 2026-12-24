import { api, runAction, showMessage } from "./api.js";
import { renderTurn, showClasses } from "./bubbles.js";
import { setUpCoins, showCoins } from "./coins.js";
import { setUpDrawers, showDrawerState } from "./drawers.js";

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
let oldestId = null;
let busy = false;
let stateRequests = 0;

/** Lock everything that would start a turn. The text field stays usable for drafts. */
function setBusy(value) {
  busy = value;
  $("#send").disabled = value;
  for (const button of log.querySelectorAll("[data-retry]")) button.disabled = value;
}

/** crypto.randomUUID() is missing on plain HTTP, which LAN setups use. */
function newTurnId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

// --- Showing turns ----------------------------------------------------------

/** Add turns at the end, or the start. Turns already shown are replaced and moved. */
function showTurns(turns, { atStart = false } = {}) {
  const nodes = turns.map((turn) => {
    elements.get(turn.client_turn_id)?.remove();
    const node = renderTurn(turn, retry);
    if (turn.id) node.dataset.turnId = turn.id;
    elements.set(turn.client_turn_id, node);
    return node;
  });
  if (atStart) log.prepend(...nodes);
  else log.append(...nodes);
  $("#empty").hidden = elements.size > 0;
}

function removeTurn(id) {
  elements.get(id)?.remove();
  elements.delete(id);
  $("#empty").hidden = elements.size > 0;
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
      if (error.code === "network" || error.code === "unknown") continue;
      throw error;
    }
    if (isPending(page)) continue;
    showTurns(page.turns);
    reveal(page.turns.at(-1)?.client_turn_id);
    return;
  }
}

// --- State around the story -------------------------------------------------

/** Fetch and show everything around the story. Only the newest request counts, so a
 *  slow answer cannot bring back old values. */
async function refreshState() {
  const request = ++stateRequests;
  const state = await api("GET", `${campaignUrl}/state`);
  if (request !== stateRequests) return;
  showCoins(state.coins);
  showDrawerState(state);
  showClasses(state.characters);
  document.body.dataset.ambience = state.ambience ?? "";
}

// --- Playing ----------------------------------------------------------------

/** After an error, ask the server what happened: a proxy can give up on a long
 *  answer while the turn is still being played. */
async function recover(turn, error) {
  if (error.status === 401) throw error;
  let page;
  try {
    page = await fetchLatest();
  } catch {
    // Unknown outcome. Retrying is safe, as the same turn id is never played twice.
    showTurns([{ ...turn, status: "failed", error: error.message }]);
    return;
  }
  showTurns(page.turns);
  const saved = page.turns.find((item) => item.client_turn_id === turn.client_turn_id);
  if (!saved) {
    removeTurn(turn.client_turn_id);
    input.value = [turn.player_text, input.value].filter(Boolean).join("\n");
  }
  if (!saved || (saved.status === "failed" && saved.error !== error.message)) {
    showMessage(status, error.message);
  }
  if (isPending(page)) await waitForAnswer();
}

function play(id, text) {
  setBusy(true);
  return run(async () => {
    const turn = { client_turn_id: id, player_text: text, status: "pending", messages: [] };
    showTurns([turn]);
    scrollToEnd();
    try {
      showTurns([await api("POST", turnsUrl, { client_turn_id: id, text })]);
    } catch (error) {
      await recover(turn, error);
    } finally {
      setBusy(false);
    }
    reveal(id);
    await refreshState();
  });
}

function retry(turn) {
  if (!busy) play(turn.client_turn_id, turn.player_text);
}

$("#composer").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if (busy || !text) return;
  input.value = "";
  play(newTurnId(), text);
});

// Enter sends where there is a real keyboard; Shift+Enter makes a new line.
input.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  if (!matchMedia("(pointer: fine)").matches) return;
  event.preventDefault();
  if (!busy) $("#composer").requestSubmit();
});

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
setUpDrawers(campaignUrl, { onChange: () => run(refreshState), showTurn });

$("#log-md").href = `${campaignUrl}/log?format=md`;
$("#log-json").href = `${campaignUrl}/log?format=json`;

run(async () => {
  // Send stays locked if loading fails.
  setBusy(true);
  const [campaign, page] = await Promise.all([api("GET", campaignUrl), fetchLatest()]);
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
