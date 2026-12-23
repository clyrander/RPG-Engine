// Tap-to-toggle tooltips for touch devices; tapping elsewhere closes them.
document.addEventListener("click", (event) => {
  const tip = event.target.closest(".tip");
  document.querySelectorAll(".tip.open").forEach((el) => {
    if (el !== tip) el.classList.remove("open");
  });
  if (tip) {
    event.preventDefault();
    tip.classList.toggle("open");
  }
});

// --- Minimal, safe Markdown renderer ---------------------------------------
// Escapes all HTML first, then applies a small subset: paragraphs, line breaks,
// **bold**, *italic* / _italic_, `code`, and --- rules.
function escapeHtml(text) {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function renderInline(text) {
  return escapeHtml(text)
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*\w])\*(?=\S)([^*\n]*?\S)\*(?!\*)/g, "$1<em>$2</em>")
    .replace(/(^|[^_\w])_(?=\S)([^_\n]*?\S)_(?![_\w])/g, "$1<em>$2</em>")
    // Quoted dialogue ("..." or “...”) is highlighted in amber via .dialogue.
    .replace(/&quot;([^\n]*?)&quot;|“([^”\n]*?)”/g, (m) => '<span class="dialogue">' + m + "</span>");
}

function renderMarkdown(text) {
  return (text || "").replace(/\r\n/g, "\n").trim().split(/\n{2,}/).map((block) => {
    if (/^\s*([-*_])\1{2,}\s*$/.test(block)) return "<hr>";
    return "<p>" + block.split("\n").map(renderInline).join("<br>") + "</p>";
  }).join("");
}

// --- Ledger widget -----------------------------------------------------------
// Finances section of the status panel plus a compact balance in the Status toggle;
// hidden unless the thread has ledger accounts.
const ledgerWidget = (function initLedger() {
  const widget = document.getElementById("ledger-widget");
  if (!widget) return { refresh() {} };
  const pill = document.getElementById("ledger-summary");
  const pillValue = document.getElementById("ledger-pill-value");
  const accountList = document.getElementById("ledger-accounts");
  const txList = document.getElementById("ledger-transactions");
  const threadId = widget.dataset.threadId;

  const fmt = (n) => Number(n || 0).toLocaleString(undefined, { maximumFractionDigits: 2 });
  const signed = (n) => (n > 0 ? "+" : "") + fmt(n);

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // The server auto-flags the first account ever created as primary, so that flag alone can get
  // "stuck" on an emptied account. The user's explicit pick is remembered per thread instead.
  const pinKey = `ledger-pin:${threadId}`;
  const isZero = (n) => Math.abs(Number(n) || 0) < 0.005;
  let pinnedId = Number(localStorage.getItem(pinKey)) || null;
  let lastData = { accounts: [], transactions: [] };

  // User-pinned account, else the first account with a non-zero balance, else the first account.
  function headerAccount(accounts) {
    return accounts.find((a) => a.id === pinnedId)
      || accounts.find((a) => !isZero(a.balance))
      || accounts[0];
  }

  async function post(url, method) {
    const resp = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: "{}" });
    if (resp.status === 401) { window.location.href = "/login"; throw new Error("Not authenticated."); }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `Request failed (${resp.status}).`);
    return data;
  }

  async function pin(account) {
    pinnedId = pinnedId === account.id ? null : account.id;  // tapping the star again un-pins
    if (pinnedId) localStorage.setItem(pinKey, String(pinnedId)); else localStorage.removeItem(pinKey);
    render(lastData);
    // Keep the server's primary flag in sync (also used as the default currency for new accounts).
    if (pinnedId) post(`/api/threads/${threadId}/ledger/accounts/${account.id}/primary`, "POST").catch(() => {});
  }

  async function closeAccount(account, btn) {
    if (!confirm(`Close the account "${account.name}"? Its transaction history is removed.`)) return;
    btn.disabled = true;
    try {
      await post(`/api/threads/${threadId}/ledger/accounts/${account.id}`, "DELETE");
      if (pinnedId === account.id) { pinnedId = null; localStorage.removeItem(pinKey); }
      await refresh();
    } catch (err) {
      btn.disabled = false;
      alert(err.message);
    }
  }

  function iconButton(label, title, className, onClick) {
    const btn = el("button", `ledger-icon-btn ${className}`, label);
    btn.type = "button";
    btn.title = title;
    btn.setAttribute("aria-label", title);
    btn.addEventListener("click", (e) => { e.stopPropagation(); onClick(btn); });
    return btn;
  }

  function render(data) {
    lastData = data;
    const accounts = data.accounts || [];
    widget.classList.toggle("hidden", accounts.length === 0);
    pill.classList.toggle("hidden", accounts.length === 0);
    if (!accounts.length) { pillValue.textContent = ""; return; }

    const primary = headerAccount(accounts);
    const text = `${fmt(primary.balance)} ${primary.currency}`;
    if (pillValue.textContent && pillValue.textContent !== text) {
      pill.classList.add("flash");
      setTimeout(() => pill.classList.remove("flash"), 1500);
    }
    pillValue.textContent = text;
    pill.title = accounts.length > 1 ? `${primary.name} (+${accounts.length - 1} more)` : primary.name;

    accountList.replaceChildren(...accounts.map((a) => {
      const li = el("li");
      const top = el("div", `ledger-row${isZero(a.balance) ? " is-zero" : ""}`);
      const name = el("span", "ledger-name");
      const pinned = a.id === pinnedId;
      name.append(
        iconButton(pinned ? "★" : "☆", pinned ? "Unpin from header" : "Show this account in the header",
          `is-pin${pinned ? " is-pinned" : ""}`, () => pin(a)),
        el("span", "truncate", a.name));
      const amount = el("span", "ledger-amount", `${fmt(a.balance)} ${a.currency}`);
      if (isZero(a.balance)) {
        amount.append(iconButton("×", `Close account "${a.name}"`, "is-close", (btn) => closeAccount(a, btn)));
      }
      top.append(name, amount);
      const parts = [];
      if (a.daily_cashflow) parts.push(`${signed(a.daily_cashflow)} ${a.currency}/day`);
      if (a.annual_yield_pct) parts.push(`${fmt(a.annual_yield_pct)}% APY`);
      li.append(top);
      if (parts.length) li.append(el("div", "ledger-sub", parts.join(" · ")));
      return li;
    }));

    const txs = data.transactions || [];
    txList.replaceChildren(...(txs.length ? txs.map((t) => {
      const li = el("li");
      const top = el("div", "ledger-row");
      top.append(el("span", "ledger-sub", `${t.tx_type} · ${t.account}`),
        el("span", t.amount < 0 ? "ledger-neg" : "ledger-pos", `${signed(t.amount)} ${t.currency}`));
      li.append(top);
      if (t.description) li.append(el("div", "truncate", t.description));
      li.title = [t.in_game_date, t.description].filter(Boolean).join(" — ");
      return li;
    }) : [el("li", "ledger-sub", "No transactions yet.")]));
  }

  async function refresh() {
    try {
      const resp = await fetch(`/api/threads/${threadId}/ledger`);
      if (!resp.ok) return;
      render(await resp.json());
    } catch (_) { /* the widget is optional; never disrupt the story */ }
  }

  refresh();
  return { refresh };
})();

// --- Party RPG: shared helpers --------------------------------------------------
const ABILITIES = { str: "strength", dex: "dexterity", con: "constitution",
  int: "intelligence", wis: "wisdom", cha: "charisma" };
const DEFAULT_SCORE = 10;

const abilityScore = (member, key) => Number(member?.attributes?.[key] ?? DEFAULT_SCORE);
const abilityMod = (score) => Math.floor((score - 10) / 2);
const signedMod = (mod) => (mod < 0 ? "−" : "+") + Math.abs(mod);

function rpgEl(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function rpgApi(url, method = "GET", body) {
  const resp = await fetch(url, {
    method, headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (resp.status === 401) { window.location.href = "/login"; throw new Error("Not authenticated."); }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || `Request failed (${resp.status}).`);
  return data;
}

function hpBar(member) {
  const pct = Math.min(Math.max((member.hp_current / Math.max(member.hp_max, 1)) * 100, 0), 100);
  const bar = rpgEl("div", `hp-bar${pct <= 25 ? " is-low" : pct <= 50 ? " is-mid" : ""}`);
  bar.setAttribute("role", "meter");
  bar.setAttribute("aria-label", `${member.name} HP`);
  bar.setAttribute("aria-valuemin", "0");
  bar.setAttribute("aria-valuemax", member.hp_max);
  bar.setAttribute("aria-valuenow", member.hp_current);
  const fill = rpgEl("div", "hp-fill");
  fill.style.width = `${pct}%`;
  bar.append(fill);
  return bar;
}

const levelText = (member) => `Level ${member.level} · ${member.xp}/${member.xp_to_next} XP`;

// Progress within the current level; the XP total itself never resets.
function xpBar(member) {
  const start = (member.level - 1) * 100;
  const pct = ((member.xp - start) / Math.max(member.xp_to_next - start, 1)) * 100;
  const bar = rpgEl("div", "xp-bar");
  bar.title = levelText(member);
  const fill = rpgEl("div", "xp-fill");
  fill.style.width = `${Math.min(Math.max(pct, 0), 100)}%`;
  bar.append(fill);
  return bar;
}

// Changes the narrator's tags caused, listed under the reply; level-ups also pop up as a toast.
function showCampaignEvents(entry, events) {
  if (!events || !events.length) return;
  const box = rpgEl("ul", "campaign-events");
  box.append(...events.map((e) => rpgEl("li", `campaign-event is-${e.kind}`, e.kind === "level" ? `⭐ ${e.text}` : e.text)));
  entry.append(box);
  const levels = events.filter((e) => e.kind === "level");
  if (!levels.length) return;
  const toast = rpgEl("div", "level-toast");
  toast.setAttribute("role", "status");
  toast.append(rpgEl("strong", "", "Level up!"), ...levels.map((e) => rpgEl("p", "", e.text)));
  document.body.append(toast);
  setTimeout(() => toast.remove(), 8000);
}

// --- Party RPG: party panel and dice rolls in the story view ----------------------
// Only rendered for party_rpg threads; every method is a no-op elsewhere.
const partyPanel = (function initPartyPanel() {
  const panel = document.getElementById("party-panel");
  if (!panel) return { refresh() {}, setRolls() {}, restoreRolls() {}, setBusy() {} };
  const threadId = panel.dataset.threadId;
  const list = document.getElementById("party-panel-list");
  const rollPanel = document.getElementById("roll-panel");
  const requestBox = document.getElementById("roll-requests");
  const memberSelect = document.getElementById("roll-member");
  const dcInput = document.getElementById("roll-dc");
  const modeSelect = document.getElementById("roll-mode");
  const input = document.getElementById("composer-input");
  const errorBox = document.getElementById("composer-error");
  const storageKey = `roll-requests:${threadId}`;
  let members = [];
  let loaded = false;
  let busy = false;
  let rolling = false;
  let pending = { messageId: null, requests: [] };

  // The dock grows with roll requests, so keep the end of the story clear of it.
  const dock = rollPanel.parentElement;
  const main = document.querySelector("main");
  const fitDock = () => { main.style.paddingBottom = `${dock.offsetHeight + 40}px`; };
  fitDock();
  new ResizeObserver(fitDock).observe(dock);

  function showError(message) {
    errorBox.textContent = message || "";
    errorBox.classList.toggle("hidden", !message);
  }

  const nameKey = (name) => String(name || "").trim().replace(/\s+/g, " ").toLowerCase();

  // Exact name, then an unambiguous first name, then generic words for the protagonist.
  function findActor(actor) {
    const key = nameKey(actor);
    const exact = members.find((m) => nameKey(m.name) === key);
    if (exact) return exact;
    const partial = members.filter((m) => nameKey(m.name).startsWith(`${key} `));
    if (partial.length === 1) return partial[0];
    if (["player", "protagonist", "you", "spelaren", "du"].includes(key)) {
      return members.find((m) => m.role === "player");
    }
    return undefined;
  }

  // Accepts "dex" as well as "dexterity"; anything else has no matching ability score.
  function findAbility(stat) {
    const key = nameKey(stat);
    return key.length < 3 ? undefined : Object.keys(ABILITIES).find((k) => ABILITIES[k].startsWith(key));
  }

  const selectedMember = () => members.find((m) => String(m.id) === memberSelect.value);

  function updateButtons() {
    const member = selectedMember();
    rollPanel.querySelectorAll("button").forEach((b) => { b.disabled = busy || rolling; });
    rollPanel.querySelectorAll("[data-roll]").forEach((btn) => {
      if (btn.dataset.roll) {
        btn.querySelector(".roll-mod").textContent = signedMod(abilityMod(abilityScore(member, btn.dataset.roll)));
      }
    });
  }

  function renderMembers() {
    list.replaceChildren(...(members.length ? members.map((m) => {
      const li = rpgEl("li", `party-chip${m.hp_current <= 0 ? " is-down" : ""}`);
      const top = rpgEl("div", "party-chip-row");
      top.append(rpgEl("span", "party-chip-name", m.name), rpgEl("span", "party-chip-ac", `AC ${m.ac}`));
      const sub = rpgEl("div", "party-chip-row party-chip-sub");
      sub.append(rpgEl("span", "truncate", `Lv ${m.level} ${m.char_class || ""}`),
        rpgEl("span", "shrink-0", `${m.hp_current}/${m.hp_max} HP`));
      li.title = levelText(m);
      li.append(top, hpBar(m), sub, xpBar(m));
      return li;
    }) : [rpgEl("li", "party-note", "No party members yet. Choose Manage to create one.")]));

    const previous = memberSelect.value;
    memberSelect.replaceChildren(...(members.length
      ? members.map((m) => new Option(m.name, m.id)) : [new Option("No character", "")]));
    const chosen = members.find((m) => String(m.id) === previous)
      || members.find((m) => m.role === "player") || members[0];
    if (chosen) memberSelect.value = String(chosen.id);
  }

  function renderRequests() {
    requestBox.classList.toggle("hidden", pending.requests.length === 0);
    requestBox.replaceChildren(...pending.requests.map((req) => {
      const key = findAbility(req.stat);
      const mod = abilityMod(key ? abilityScore(findActor(req.actor), key) : DEFAULT_SCORE);
      const btn = rpgEl("button", "roll-request");
      btn.type = "button";
      btn.title = "Roll and add the result to your message";
      btn.append(rpgEl("strong", "", `🎲 ${req.actor} · ${(key || req.stat).toUpperCase()} ${signedMod(mod)} · DC ${req.dc}`));
      if (req.reason) btn.append(rpgEl("span", "", req.reason));
      btn.addEventListener("click", () => rollRequest(req));
      return btn;
    }));
    updateButtons();
  }

  function saveRequests() {
    try { sessionStorage.setItem(storageKey, JSON.stringify(pending)); } catch (_) { /* optional */ }
  }

  async function refresh() {
    try {
      const data = await rpgApi(`/api/threads/${threadId}/party`);
      members = data.members.filter((m) => m.is_active);
      loaded = true;
      document.getElementById("party-silver").textContent = data.silver;
      renderMembers();
      renderRequests();
    } catch (_) {
      if (!loaded) list.replaceChildren(rpgEl("li", "party-note", "Could not load the party."));
    }
  }

  function insertResult(text) {
    const current = input.value.trimEnd();
    input.value = current ? `${current}\n${text}` : text;
    input.dispatchEvent(new Event("input"));  // lets the composer resize itself
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }

  // Symbols instead of words: the narrator answers in the language of the latest message.
  function formatResult({ name, label, reason }, result) {
    const dice = result.raw_rolls.length > 1 ? `(${result.raw_rolls.join(", ")}) → ${result.chosen}` : `${result.chosen}`;
    const mod = result.modifier ? ` ${result.modifier < 0 ? "−" : "+"} ${Math.abs(result.modifier)} = ${result.total}` : "";
    const outcome = result.dc === undefined ? "" : ` vs DC ${result.dc} ${result.success ? "✅" : "❌"}`;
    return `🎲 ${[name, label].filter(Boolean).join(" · ")}${reason ? ` (${reason})` : ""}: d20 ${dice}${mod}${outcome}`;
  }

  // `describe` runs once the party is loaded, so ability scores are never guessed.
  async function roll(describe) {
    if (busy || rolling) return false;
    rolling = true;
    updateButtons();
    showError("");
    try {
      if (!loaded) await refresh();
      if (!loaded) throw new Error("Could not load the party. Please try again.");
      const spec = describe();
      const body = { thread_id: Number(threadId) };
      if (spec.dc === null) body.modifier = abilityMod(spec.score);
      else { body.dc = spec.dc; body.attr_score = spec.score; }
      if (modeSelect.value) body[modeSelect.value] = true;
      const result = await rpgApi("/api/rpg/roll", "POST", body);
      insertResult(formatResult(spec, result));
      modeSelect.value = "";
      return true;
    } catch (err) {
      showError(err.message || "Could not roll the dice.");
      return false;
    } finally {
      rolling = false;
      updateButtons();
    }
  }

  async function rollRequest(req) {
    const done = await roll(() => {
      const key = findAbility(req.stat);
      return { name: req.actor, label: (key || req.stat).toUpperCase(), reason: req.reason, dc: req.dc,
        score: key ? abilityScore(findActor(req.actor), key) : DEFAULT_SCORE };
    });
    if (!done) return;
    pending.requests = pending.requests.filter((r) => r !== req);
    saveRequests();
    renderRequests();
  }

  rollPanel.querySelectorAll("[data-roll]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.dataset.roll;
      const done = await roll(() => {
        const member = selectedMember();
        return { name: member?.name, label: key.toUpperCase(), dc: dcInput.value === "" ? null : Number(dcInput.value),
          score: key ? abilityScore(member, key) : DEFAULT_SCORE };
      });
      if (done) dcInput.value = "";
    });
  });
  memberSelect.addEventListener("change", updateButtons);

  renderMembers();
  updateButtons();
  refresh();
  return {
    refresh,
    // Requests belong to the latest reply and replace any earlier ones.
    setRolls(messageId, requests) {
      pending = { messageId, requests: requests || [] };
      saveRequests();
      renderRequests();
    },
    // The server does not store requests; keep them across a visit to the party page.
    restoreRolls(messageId) {
      try {
        const saved = JSON.parse(sessionStorage.getItem(storageKey) || "null");
        if (saved && messageId && saved.messageId === messageId) { pending = saved; renderRequests(); }
      } catch (_) { /* optional */ }
    },
    setBusy(state) { busy = state; updateButtons(); },
  };
})();

// --- Party RPG: character creator page --------------------------------------------
(function initPartyPage() {
  const page = document.getElementById("party-page");
  if (!page) return;
  const threadId = page.dataset.threadId;
  const list = document.getElementById("party-list");
  const listError = document.getElementById("party-list-error");
  const form = document.getElementById("party-form");
  const formError = document.getElementById("party-form-error");
  const formTitle = document.getElementById("party-form-title");
  const saveBtn = document.getElementById("party-form-save");
  const cancelBtn = document.getElementById("party-form-cancel");
  const FIELDS = ["name", "role", "race", "char_class", "hp_max", "ac", "personality", "backstory",
    "secrets_or_goals", "appearance_tags"];
  let members = [];
  let editing = null;

  function setError(box, message) {
    box.textContent = message || "";
    box.classList.toggle("hidden", !message);
  }

  // Starting gear of a new character: the player's own items plus the selected equipment tags.
  const gearName = document.getElementById("gear-name");
  const gearQty = document.getElementById("gear-qty");
  const gearCategory = document.getElementById("gear-category");
  const gearList = document.getElementById("gear-list");
  let gear = [];

  function renderGear() {
    gearList.replaceChildren(...gear.map((item) => {
      const li = rpgEl("li", "", `${item.qty} × ${item.name} (${item.category})`);
      li.append(button("Remove", item.name, "is-danger", () => { gear = gear.filter((i) => i !== item); renderGear(); }));
      return li;
    }));
  }

  function addGear() {
    const name = gearName.value.trim();
    if (!name) return;
    gear.push({ name, qty: Math.max(Math.trunc(Number(gearQty.value)) || 1, 1), category: gearCategory.value });
    gearName.value = "";
    gearQty.value = 1;
    renderGear();
  }

  function startingItems() {
    addGear();  // an item typed but not yet added still counts
    const tagged = [...form.querySelectorAll('[data-item-category][aria-pressed="true"]')].map(({ dataset }) => ({
      name: dataset.tag.charAt(0).toUpperCase() + dataset.tag.slice(1), category: dataset.itemCategory, equipped: true }));
    return [...tagged, ...gear];
  }

  document.getElementById("gear-add").addEventListener("click", () => { addGear(); gearName.focus(); });
  [gearName, gearQty].forEach((el) => el.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); addGear(); gearName.focus(); }
  }));

  // Fill the form with a member, or reset it for a new one.
  function openForm(member = null) {
    editing = member;
    form.reset();
    gear = [];
    renderGear();
    setError(formError, "");
    if (member) {
      FIELDS.forEach((key) => { form.elements[key].value = member[key] ?? ""; });
      form.querySelectorAll("[data-ability]").forEach((el) => { el.value = abilityScore(member, el.dataset.ability); });
    } else {
      form.elements.role.value = members.some((m) => m.role === "player") ? "companion" : "player";
    }
    formTitle.textContent = member ? `Edit ${member.name}` : "New member";
    saveBtn.textContent = member ? "Save changes" : "Add to party";
    cancelBtn.classList.toggle("hidden", !member);
  }

  function button(label, name, className, onClick) {
    const btn = rpgEl("button", `btn-ghost py-1 text-xs ${className}`, label);
    btn.type = "button";
    btn.setAttribute("aria-label", `${label} ${name}`);
    btn.addEventListener("click", () => onClick(btn));
    return btn;
  }

  async function remove(member, btn) {
    if (!confirm(`Remove ${member.name} from the party? This cannot be undone.`)) return;
    btn.disabled = true;
    setError(listError, "");
    try {
      await rpgApi(`/api/party/${member.id}`, "DELETE");
      members = members.filter((m) => m.id !== member.id);
      render();
      if (editing && editing.id === member.id) openForm();
    } catch (err) {
      btn.disabled = false;
      setError(listError, err.message);
    }
  }

  function memberCard(member) {
    const card = rpgEl("article", "card party-card p-4");
    const head = rpgEl("div", "flex items-start justify-between gap-3");
    const title = rpgEl("div", "min-w-0");
    title.append(rpgEl("h3", "break-words font-serif text-lg font-semibold text-zinc-100", member.name),
      rpgEl("p", "text-sm text-zinc-400", [member.race, member.char_class].filter(Boolean).join(" ") || "No race or class"));
    head.append(title, rpgEl("span", `role-badge${member.role === "player" ? " is-player" : ""}`,
      member.is_active ? member.role : `${member.role} · inactive`));

    const vitals = rpgEl("div", "mb-1 mt-3 flex justify-between text-xs text-zinc-400");
    vitals.append(rpgEl("span", "", `HP ${member.hp_current}/${member.hp_max}`), rpgEl("span", "", `AC ${member.ac}`));
    title.append(rpgEl("p", "text-xs text-zinc-400", levelText(member)));

    const stats = rpgEl("dl", "stat-grid mt-3");
    Object.keys(ABILITIES).forEach((key) => {
      const score = abilityScore(member, key);
      const box = rpgEl("div", "stat-box");
      const value = rpgEl("dd", "stat-value", String(score));
      value.append(rpgEl("span", "stat-mod", signedMod(abilityMod(score))));
      box.append(rpgEl("dt", "stat-label", key.toUpperCase()), value);
      stats.append(box);
    });

    card.append(head, vitals, hpBar(member), stats);
    if (member.personality) card.append(rpgEl("p", "mt-3 line-clamp-2 text-sm text-zinc-400", member.personality));
    const actions = rpgEl("div", "mt-3 flex justify-end gap-2");
    actions.append(
      button("Edit", member.name, "", () => {
        openForm(member);
        formTitle.scrollIntoView({ behavior: "smooth", block: "start" });
        form.elements.name.focus({ preventScroll: true });
      }),
      button("Remove", member.name, "is-danger", (btn) => remove(member, btn)));
    card.append(actions);
    return card;
  }

  function render() {
    list.replaceChildren(...(members.length ? members.map(memberCard)
      : [rpgEl("p", "card p-6 text-center text-sm text-zinc-500", "No one has joined yet. Create your own character first.")]));
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (saveBtn.disabled) return;
    const target = editing;
    const body = Object.fromEntries(new FormData(form).entries());
    body.hp_max = Number(body.hp_max);
    body.ac = Number(body.ac);
    body.attributes = {};
    form.querySelectorAll("[data-ability]").forEach((el) => { body.attributes[el.dataset.ability] = Number(el.value); });
    if (target) delete body.starting_silver;
    else body.starting_items = startingItems();
    // An unhurt member stays unhurt when max HP changes.
    if (target && target.hp_current === target.hp_max && body.hp_max !== target.hp_max) body.hp_current = body.hp_max;
    saveBtn.disabled = true;
    setError(formError, "");
    try {
      const saved = target ? await rpgApi(`/api/party/${target.id}`, "PUT", body)
        : await rpgApi(`/api/threads/${threadId}/party`, "POST", body);
      members = target ? members.map((m) => (m.id === saved.id ? saved : m)) : [...members, saved];
      render();
      openForm();
    } catch (err) {
      setError(formError, err.message);
    } finally {
      saveBtn.disabled = false;
    }
  });
  cancelBtn.addEventListener("click", () => openForm());

  // Saving stays disabled until the list is known, so a late response cannot overwrite a new member.
  saveBtn.disabled = true;
  rpgApi(`/api/threads/${threadId}/party`).then((data) => {
    members = data.members;
    render();
    if (members.some((m) => m.role === "player")) form.elements.role.value = "companion";
  }).catch((err) => {
    list.replaceChildren();
    setError(listError, err.message);
  }).finally(() => { saveBtn.disabled = false; });
})();

// --- Header status dropdown ---------------------------------------------------
// The "Status ▾" toggle opens a panel right under the header with the full scene status and
// ledger. Clicking outside or pressing Escape closes it. On mobile the header hides on scroll down.
(function initStatusPanel() {
  const header = document.getElementById("app-header");
  if (!header) return;
  const mobile = window.matchMedia("(max-width: 768px)");
  const toggle = document.getElementById("status-toggle");
  const panel = document.getElementById("status-panel");

  function setOpen(open) {
    if (!panel) return;
    panel.classList.toggle("hidden", !open);
    toggle.setAttribute("aria-expanded", String(open));
  }

  if (toggle && panel) {
    toggle.addEventListener("click", () => setOpen(panel.classList.contains("hidden")));
    document.addEventListener("click", (e) => {
      // Clicks inside the panel (pin/close account buttons) keep it open; buttons may re-render
      // and detach themselves, so a detached target also counts as "inside".
      if (!e.target.isConnected || panel.contains(e.target) || toggle.contains(e.target)) return;
      setOpen(false);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !panel.classList.contains("hidden")) { setOpen(false); toggle.focus(); }
    });
  }

  // Auto-hide on scroll down, reveal on scroll up (mobile only, never while the panel is open).
  let lastY = window.scrollY;
  header.style.transition = "transform .2s ease";
  window.addEventListener("scroll", () => {
    const y = window.scrollY;
    const panelOpen = panel && !panel.classList.contains("hidden");
    const hide = mobile.matches && !panelOpen && y > lastY && y > header.offsetHeight;
    if (Math.abs(y - lastY) > 4 || y <= 0) {
      header.style.transform = hide ? "translateY(-100%)" : "";
      lastY = y;
    }
  }, { passive: true });
})();

// --- Story reader ------------------------------------------------------------
(function initStory() {
  const log = document.getElementById("story-log");
  if (!log) return;

  const threadId = log.dataset.threadId;
  const imagesEnabled = log.dataset.imagesEnabled === "true";
  const form = document.getElementById("composer");
  const input = document.getElementById("composer-input");
  const sendBtn = document.getElementById("composer-send");
  const loading = document.getElementById("story-loading");
  const errorBox = document.getElementById("composer-error");
  const empty = document.getElementById("story-empty");
  let busy = false;

  function appendMessage(msg, scroll = true) {
    if (empty) empty.classList.add("hidden");
    const el = document.createElement("article");
    el.className = "story-entry";
    el.dataset.role = msg.role;
    if (msg.id) el.dataset.id = msg.id;
    el.dataset.content = msg.content;
    el.innerHTML = msg.role === "user"
      ? '<div class="prose-user">' + renderMarkdown(msg.content) + "</div>"
      : '<div class="prose-story">' + renderMarkdown(msg.content) + "</div>";
    if (msg.image_url) setSceneImage(el, msg.image_url);
    log.appendChild(el);
    if (scroll) el.scrollIntoView({ behavior: "smooth", block: "start" });
    return el;
  }

  // Scene illustration shown at the top of a narrator reply; replaces any previous one.
  function setSceneImage(entry, url) {
    let fig = entry.querySelector(".scene-figure");
    if (!fig) {
      fig = document.createElement("figure");
      fig.className = "scene-figure";
      entry.prepend(fig);
    }
    const link = document.createElement("a");
    link.href = url; link.target = "_blank"; link.rel = "noopener"; link.title = "Open full size";
    const img = document.createElement("img");
    img.src = url; img.alt = "Scene illustration"; img.loading = "lazy"; img.className = "scene-image";
    link.appendChild(img);
    fig.replaceChildren(link);
    return fig;
  }

  function showScenePlaceholder(entry, show) {
    let ph = entry.querySelector(".scene-placeholder");
    if (!show) { if (ph) ph.remove(); return; }
    if (ph) return;
    ph = document.createElement("div");
    ph.className = "scene-placeholder";
    ph.setAttribute("role", "status");
    ph.innerHTML = '<span class="pulse-dot"></span><span>Illustrating the scene…</span>';
    const fig = entry.querySelector(".scene-figure");
    if (fig) fig.after(ph); else entry.prepend(ph);
  }

  let illustrating = false;
  async function illustrate(entry, btn) {
    if (illustrating || busy || !entry.dataset.id) return;
    illustrating = true;
    showError("");
    btn.disabled = true;
    btn.textContent = "Illustrating…";
    showScenePlaceholder(entry, true);
    try {
      const resp = await fetch(`/api/messages/${entry.dataset.id}/illustrate`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
      });
      if (resp.status === 401) { window.location.href = "/login"; return; }
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(data.error || `Request failed (${resp.status}).`);
      entry.dataset.imageUrl = data.image_url;
      const fig = setSceneImage(entry, data.image_url);
      const names = (data.matched_entries || []).map((e) => e.name);
      if (names.length) {
        const cap = document.createElement("figcaption");
        cap.className = "scene-caption";
        cap.textContent = `Codex: ${names.join(", ")}`;
        fig.appendChild(cap);
      }
    } catch (err) {
      showError(err.message || "Could not illustrate the scene.");
    } finally {
      illustrating = false;
      showScenePlaceholder(entry, false);
      refreshActions();
    }
  }

  // --- Edit / Regenerate (latest exchange only) ---
  function actionButton(label, title, onClick) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "msg-action";
    btn.textContent = label;
    btn.title = title;
    btn.addEventListener("click", onClick);
    return btn;
  }

  // Latest user/assistant pair, only when the log ends with a persisted exchange.
  function latestPair() {
    const entries = log.querySelectorAll(".story-entry");
    const reply = entries[entries.length - 1];
    const prompt = entries[entries.length - 2];
    if (!reply || !prompt || reply.dataset.role !== "assistant" || prompt.dataset.role !== "user") return null;
    if (!reply.dataset.id || !prompt.dataset.id) return null;
    return { prompt, reply };
  }

  // Copy text to the clipboard; falls back to a hidden textarea + execCommand on insecure origins.
  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(text); return true; } catch (_) { /* fall through */ }
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.cssText = "position:fixed;top:0;left:0;opacity:0;pointer-events:none;";
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
    area.remove();
    return ok;
  }

  // Discreet Copy button: copies the message's raw text (line breaks preserved, no HTML).
  function copyButton(entry) {
    const btn = actionButton("Copy", "Copy this message's text", async () => {
      const ok = await copyText(entry.dataset.content || "");
      btn.textContent = ok ? "Copied!" : "Copy failed";
      btn.classList.toggle("is-done", ok);
      clearTimeout(btn._resetTimer);
      btn._resetTimer = setTimeout(() => { btn.textContent = "Copy"; btn.classList.remove("is-done"); }, 1500);
    });
    btn.classList.add("msg-copy");
    return btn;
  }

  // Action bar for an entry, created on demand (Copy always comes first).
  function actionBar(entry) {
    let bar = entry.querySelector(":scope > .msg-actions");
    if (!bar) {
      bar = document.createElement("div");
      bar.className = "msg-actions";
      bar.append(copyButton(entry));
      if (entry.querySelector(".msg-edit")) bar.classList.add("hidden");  // editor open
      entry.appendChild(bar);
    }
    return bar;
  }

  function refreshActions() {
    log.querySelectorAll(".msg-actions").forEach((n) => n.remove());
    // Every message gets Copy; every persisted narrator reply also gets an in-place Edit.
    log.querySelectorAll(".story-entry").forEach((entry) => {
      const bar = actionBar(entry);
      if (entry.dataset.role === "assistant" && entry.dataset.id) {
        bar.append(actionButton("Edit", "Edit the narrator's text in place (no new reply is generated)",
          () => startNarratorEdit(entry)));
      }
    });
    const pair = latestPair();
    if (!pair) return;
    const userBar = actionBar(pair.prompt);
    userBar.append(actionButton("Edit", "Edit this message and get a new reply", () => startEdit(pair)));
    // Reuse the reply's Edit bar so all its actions sit on one row.
    const replyBar = pair.reply.querySelector(":scope > .msg-actions") || document.createElement("div");
    replyBar.className = "msg-actions";
    replyBar.append(actionButton("Regenerate", "Discard this reply (and its status/ledger changes) and write a new one",
      () => regenerate(pair)));
    if (imagesEnabled) {
      const hasImage = !!pair.reply.querySelector(".scene-figure");
      const btn = actionButton(hasImage ? "Re-illustrate" : "Illustrate Scene",
        "Generate an image of this scene using matching Codex entries", () => illustrate(pair.reply, btn));
      replyBar.append(btn);
    }
    if (pair.reply.querySelector(".msg-edit")) replyBar.classList.add("hidden");  // editor open
    pair.reply.appendChild(replyBar);
    // Don't allow regenerate/edit to race an in-flight illustration.
    if (illustrating) setActionsDisabled(true);
  }

  function setActionsDisabled(state) {
    // Copy is harmless while busy, so it stays enabled.
    log.querySelectorAll(".msg-action:not(.msg-copy)").forEach((b) => { b.disabled = state; });
  }

  // Inline editor replacing the user bubble; `draft` restores text after a failed resend.
  function startEdit(pair, draft) {
    if (busy || illustrating || pair.prompt.querySelector(".msg-edit")) return;
    const { prompt } = pair;
    const view = prompt.querySelector(".prose-user");
    const bar = prompt.querySelector(".msg-actions");
    view.classList.add("hidden");
    if (bar) bar.classList.add("hidden");

    const box = document.createElement("div");
    box.className = "msg-edit";
    const area = document.createElement("textarea");
    area.className = "input resize-none leading-relaxed";
    area.maxLength = 8000;
    area.value = draft ?? prompt.dataset.content ?? "";
    area.setAttribute("aria-label", "Edit your message");
    const grow = () => { area.style.height = "auto"; area.style.height = Math.min(area.scrollHeight, 320) + "px"; };
    area.addEventListener("input", grow);

    const row = document.createElement("div");
    row.className = "mt-2 flex items-center justify-end gap-2";
    const hint = document.createElement("span");
    hint.className = "mr-auto text-xs text-zinc-500";
    hint.textContent = "Enter to resend · Esc to cancel. The reply below will be replaced.";
    const cancel = document.createElement("button");
    cancel.type = "button"; cancel.className = "btn-ghost py-1.5 text-xs"; cancel.textContent = "Cancel";
    const save = document.createElement("button");
    save.type = "button"; save.className = "btn-primary py-1.5 text-xs"; save.textContent = "Save & resend";
    row.append(hint, cancel, save);
    box.append(area, row);
    prompt.appendChild(box);

    const close = () => { box.remove(); view.classList.remove("hidden"); if (bar) bar.classList.remove("hidden"); };
    const submit = () => {
      const content = area.value.trim();
      if (!content || busy) return;
      close();
      if (content === (prompt.dataset.content || "").trim()) return;
      // Preview the new text while the narrator rewrites.
      view.innerHTML = renderMarkdown(content);
      replaceTurn(pair, `/api/threads/${threadId}/messages/${prompt.dataset.id}`, "PUT", content, () => {
        view.innerHTML = renderMarkdown(prompt.dataset.content || "");
        startEdit(pair, content);
      });
    };
    cancel.addEventListener("click", close);
    save.addEventListener("click", submit);
    area.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); }
      else if (e.key === "Escape") { e.preventDefault(); close(); }
    });
    grow();
    area.focus();
    area.setSelectionRange(area.value.length, area.value.length);
  }

  // Inline editor for a narrator reply; saves the text straight to the database via PATCH.
  function startNarratorEdit(entry) {
    if (busy || illustrating || entry.querySelector(".msg-edit")) return;
    const view = entry.querySelector(".prose-story");
    const bar = entry.querySelector(":scope > .msg-actions");
    view.classList.add("hidden");
    if (bar) bar.classList.add("hidden");

    const box = document.createElement("div");
    box.className = "msg-edit";
    const area = document.createElement("textarea");
    area.className = "input msg-edit-story resize-none leading-relaxed";
    area.value = entry.dataset.content || "";
    area.setAttribute("aria-label", "Edit the narrator's text");
    const grow = () => { area.style.height = "auto"; area.style.height = Math.min(area.scrollHeight, 480) + "px"; };
    area.addEventListener("input", grow);

    const err = document.createElement("div");
    err.className = "mt-2 hidden rounded-lg border border-red-800/60 bg-red-950/40 px-3 py-2 text-sm text-red-300";
    err.setAttribute("role", "alert");
    const row = document.createElement("div");
    row.className = "mt-2 flex items-center justify-end gap-2";
    const hint = document.createElement("span");
    hint.className = "mr-auto text-xs text-zinc-500";
    hint.textContent = "Ctrl+Enter to save · Esc to cancel. No new reply is generated.";
    const cancel = document.createElement("button");
    cancel.type = "button"; cancel.className = "btn-ghost py-1.5 text-xs"; cancel.textContent = "Cancel";
    const save = document.createElement("button");
    save.type = "button"; save.className = "btn-primary py-1.5 text-xs"; save.textContent = "Save";
    row.append(hint, cancel, save);
    box.append(area, err, row);
    entry.appendChild(box);

    const close = () => {
      box.remove();
      view.classList.remove("hidden");
      // The bar may have been rebuilt meanwhile (e.g. after an illustration); rebuild if detached.
      if (bar && bar.isConnected) bar.classList.remove("hidden"); else refreshActions();
    };
    let saving = false;
    const submit = async () => {
      const content = area.value.trim();
      if (!content || saving) return;
      if (content === (entry.dataset.content || "").trim()) { close(); return; }
      saving = true;
      save.disabled = true;
      entry.classList.add("is-saving");
      try {
        const resp = await fetch(`/api/threads/${threadId}/messages/${entry.dataset.id}`, {
          method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content }),
        });
        if (resp.status === 401) { window.location.href = "/login"; return; }
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(data.error || `Request failed (${resp.status}).`);
        entry.dataset.content = data.message.content;
        view.innerHTML = renderMarkdown(data.message.content);
        close();
      } catch (e) {
        err.textContent = e.message || "Could not save the edit.";
        err.classList.remove("hidden");
      } finally {
        saving = false;
        save.disabled = false;
        entry.classList.remove("is-saving");
      }
    };
    cancel.addEventListener("click", close);
    save.addEventListener("click", submit);
    area.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); submit(); }
      else if (e.key === "Escape") { e.preventDefault(); close(); }
    });
    grow();
    area.focus();
  }

  function regenerate(pair) {
    if (busy || illustrating) return;
    replaceTurn(pair, `/api/threads/${threadId}/messages/${pair.reply.dataset.id}/regenerate`, "POST");
  }

  // Shared flow for edit + regenerate. The old reply is only dimmed while waiting, and is
  // swapped out once the server confirms, so a failure leaves the story untouched.
  async function replaceTurn(pair, url, method, content, onFail) {
    showError("");
    setBusy(true);
    setActionsDisabled(true);
    pair.reply.classList.add("is-replacing");
    let failed = false;
    try {
      const resp = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(content === undefined ? {} : { content }),
      });
      if (resp.status === 401) { window.location.href = "/login"; return; }
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(data.error || `Request failed (${resp.status}).`);
      pair.prompt.remove();
      pair.reply.remove();
      appendMessage(data.user_message, false);
      showCampaignEvents(appendMessage(data.assistant_message), data.campaign_events);
      updateStatus(data.status, true);
      updateCodexLink(data.location_entry);
      ledgerWidget.refresh();
      partyPanel.setRolls(data.assistant_message.id, data.roll_requests);
      partyPanel.refresh();
    } catch (err) {
      pair.reply.classList.remove("is-replacing");
      showError(err.message || "Something went wrong.");
      failed = true;
    } finally {
      setBusy(false);
      refreshActions();
    }
    if (failed && onFail) onFail();
  }

  // `replaceAll` also clears fields that became empty (used when a turn is rewound).
  function updateStatus(status, replaceAll = false) {
    Object.entries(status || {}).forEach(([key, value]) => {
      const pill = document.querySelector(`[data-status="${key}"]`);
      if (!pill || (!value && !replaceAll)) return;
      const slot = pill.querySelector(".status-value");
      const text = value || `No ${(pill.title || key).toLowerCase()} set`;
      if (slot.textContent === text) return;
      slot.textContent = text;
      pill.classList.toggle("is-empty", !value);
      pill.classList.add("flash");
      setTimeout(() => pill.classList.remove("flash"), 1500);
      if (key === "location") {
        // Keep the compact summary in the Status toggle in sync.
        const summary = document.getElementById("status-summary-location");
        if (summary) {
          summary.lastChild.textContent = " " + (value || "No location");
          summary.classList.toggle("is-empty", !value);
          summary.classList.add("flash");
          setTimeout(() => summary.classList.remove("flash"), 1500);
        }
      }
    });
  }

  // Show the camera link when the current location matches a Codex entry.
  function updateCodexLink(entry) {
    const link = document.getElementById("status-codex-link");
    if (!link) return;
    link.classList.toggle("hidden", !entry);
    link.href = entry ? `/codex?entry=${entry.id}` : "#";
    link.title = entry ? `Open ${entry.name} in the Codex` : "";
  }

  function setBusy(state) {
    busy = state;
    sendBtn.disabled = state;
    sendBtn.classList.toggle("opacity-50", state);
    partyPanel.setBusy(state);
    loading.classList.toggle("hidden", !state);
    loading.classList.toggle("flex", state);
    if (state) loading.scrollIntoView({ behavior: "smooth", block: "end" });
  }

  function showError(message) {
    errorBox.textContent = message || "";
    errorBox.classList.toggle("hidden", !message);
  }

  function autoGrow() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 240) + "px";
  }

  async function send() {
    const content = input.value.trim();
    if (!content || busy) return;
    showError("");
    log.querySelectorAll(".msg-actions, .msg-edit").forEach((n) => n.remove());
    log.querySelectorAll(".prose-user.hidden, .prose-story.hidden").forEach((n) => n.classList.remove("hidden"));
    // Optimistic render; rolled back if the request fails so the text is not lost.
    const pending = appendMessage({ role: "user", content });
    input.value = "";
    autoGrow();
    setBusy(true);
    try {
      const resp = await fetch(`/api/threads/${threadId}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content }),
      });
      if (resp.status === 401) { window.location.href = "/login"; return; }
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(data.error || `Request failed (${resp.status}).`);
      pending.dataset.id = data.user_message.id;
      showCampaignEvents(appendMessage(data.assistant_message), data.campaign_events);
      updateStatus(data.status);
      updateCodexLink(data.location_entry);
      ledgerWidget.refresh();
      partyPanel.setRolls(data.assistant_message.id, data.roll_requests);
      partyPanel.refresh();
    } catch (err) {
      pending.remove();
      if (empty && !log.querySelector(".story-entry")) empty.classList.remove("hidden");
      input.value = content;
      autoGrow();
      showError(err.message || "Something went wrong.");
    } finally {
      setBusy(false);
      refreshActions();
      input.focus();
    }
  }

  const initial = JSON.parse(document.getElementById("initial-messages").textContent || "[]");
  initial.forEach((m) => appendMessage(m, false));
  refreshActions();
  if (initial.length) partyPanel.restoreRolls(initial[initial.length - 1].id);
  if (initial.length) window.scrollTo(0, document.body.scrollHeight);

  input.addEventListener("input", autoGrow);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send();
    }
  });
  form.addEventListener("submit", (e) => { e.preventDefault(); send(); });

  const select = document.getElementById("thread-select");
  if (select) select.addEventListener("change", () => { window.location.href = `/?thread=${select.value}`; });

  // New story modal: pick a mode; a new party_rpg story starts in the character creator.
  const newBtn = document.getElementById("new-thread");
  const newModal = document.getElementById("new-thread-modal");
  const newForm = document.getElementById("new-thread-form");
  const newError = document.getElementById("new-thread-error");
  const createBtn = document.getElementById("new-thread-create");

  function setNewModal(open) {
    newModal.classList.toggle("hidden", !open);
    document.body.style.overflow = open ? "hidden" : "";
    if (open) {
      newForm.reset();
      newError.classList.add("hidden");
      newForm.querySelector("input:checked").focus();
    } else {
      newBtn.focus();
    }
  }

  newBtn.addEventListener("click", () => setNewModal(true));
  newModal.addEventListener("click", (e) => {
    if (e.target === newModal || e.target.closest("[data-close]")) setNewModal(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !newModal.classList.contains("hidden")) setNewModal(false);
  });
  newForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    createBtn.disabled = true;
    newError.classList.add("hidden");
    try {
      const data = await rpgApi("/api/threads", "POST", { mode: new FormData(newForm).get("mode") });
      window.location.href = data.mode === "party_rpg" ? `/threads/${data.id}/party` : `/?thread=${data.id}`;
    } catch (_) {
      newError.textContent = "Could not create a new story.";
      newError.classList.remove("hidden");
    } finally {
      createBtn.disabled = false;
    }
  });
})();

// --- Codex (lore gallery) ----------------------------------------------------
(function initCodex() {
  const grid = document.getElementById("codex-grid");
  if (!grid) return;

  const addModal = document.getElementById("add-modal");
  const addForm = document.getElementById("add-form");
  const addError = document.getElementById("add-error");
  const entryModal = document.getElementById("entry-modal");
  const gallery = document.getElementById("entry-gallery");
  const galleryEmpty = document.getElementById("entry-gallery-empty");
  const genForm = document.getElementById("generate-form");
  const genInput = document.getElementById("generate-context");
  const genBtn = document.getElementById("generate-btn");
  const genStatus = document.getElementById("generate-status");
  const genError = document.getElementById("generate-error");
  const imagesEnabled = grid.dataset.imagesEnabled === "true";
  let current = null;
  let generating = false;

  function setError(box, message) {
    box.textContent = message || "";
    box.classList.toggle("hidden", !message);
  }

  async function api(url, options = {}) {
    const resp = await fetch(url, { headers: { "Content-Type": "application/json" }, ...options });
    if (resp.status === 401) { window.location.href = "/login"; throw new Error("Not authenticated."); }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `Request failed (${resp.status}).`);
    return data;
  }

  function openModal(modal) { modal.classList.remove("hidden"); document.body.style.overflow = "hidden"; }
  function closeModal(modal) {
    modal.classList.add("hidden");
    document.body.style.overflow = "";
    // Cancelling an edit started from the detail modal returns to that modal.
    const editModalEl = document.getElementById("edit-modal");
    if (modal === editModalEl && entryModal.classList.contains("hidden") && current) {
      openModal(entryModal);
      return;
    }
    if (modal !== entryModal || !current) return;
    current = null;
    // Drop ?entry= so a reload does not reopen the modal; reload cards if images changed.
    const url = new URL(window.location.href);
    url.searchParams.delete("entry");
    if (entryModal.dataset.dirty === "1") window.location.href = url.toString();
    else history.replaceState(null, "", url.toString());
  }

  document.querySelectorAll(".modal-backdrop").forEach((modal) => {
    modal.addEventListener("click", (e) => {
      if (e.target === modal || e.target.closest("[data-close]")) closeModal(modal);
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") document.querySelectorAll(".modal-backdrop:not(.hidden)").forEach(closeModal);
  });

  // Add entry
  document.getElementById("codex-add").addEventListener("click", () => {
    setError(addError, "");
    openModal(addModal);
    document.getElementById("add-name").focus();
  });
  addForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(addForm).entries());
    try {
      const entry = await api("/api/lore", { method: "POST", body: JSON.stringify(body) });
      window.location.href = `/codex?category=${encodeURIComponent(entry.category)}&entry=${entry.id}`;
    } catch (err) {
      setError(addError, err.message);
    }
  });

  // Entry detail
  function imageFigure(img) {
    const fig = document.createElement("figure");
    fig.className = "overflow-hidden rounded-lg border border-zinc-800 bg-zinc-900/40";
    const link = document.createElement("a");
    link.href = img.url; link.target = "_blank"; link.rel = "noopener";
    const el = document.createElement("img");
    el.src = img.url; el.alt = img.prompt_used; el.loading = "lazy"; el.className = "codex-thumb";
    link.appendChild(el);
    const cap = document.createElement("figcaption");
    cap.className = "line-clamp-2 p-2 text-xs text-zinc-500";
    cap.title = img.prompt_used;
    cap.textContent = img.prompt_used;
    fig.append(link, cap);
    return fig;
  }

  function renderCount(n) {
    document.getElementById("entry-count").textContent = `(${n})`;
    galleryEmpty.classList.toggle("hidden", n > 0);
  }

  async function openEntry(id) {
    try {
      const entry = await api(`/api/lore/${id}`);
      current = entry;
      entryModal.dataset.dirty = "0";
      document.getElementById("entry-category").textContent = entry.category;
      document.getElementById("entry-name").textContent = entry.name;
      document.getElementById("entry-desc").textContent = entry.short_desc;
      const kwEl = document.getElementById("entry-keywords");
      kwEl.textContent = entry.keywords ? `Keywords: ${entry.keywords}` : "";
      kwEl.classList.toggle("hidden", !entry.keywords);
      document.getElementById("entry-long-desc").textContent = entry.long_desc || "";
      document.getElementById("entry-long-desc-box").classList.toggle("hidden", !entry.long_desc);
      document.getElementById("entry-prompt").textContent = entry.visual_prompt_base || "(none)";
      gallery.replaceChildren(...entry.images.map(imageFigure));
      renderCount(entry.images.length);
      genInput.value = "";
      setError(genError, imagesEnabled ? "" : "Image generation is not configured. Set it up in Settings.");
      genBtn.disabled = !imagesEnabled;
      genBtn.classList.toggle("opacity-50", !imagesEnabled);
      openModal(entryModal);
    } catch (err) {
      alert(err.message);
    }
  }

  grid.querySelectorAll("[data-entry-id]").forEach((card) => {
    card.addEventListener("click", () => openEntry(card.dataset.entryId));
  });

  genForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!current || generating || !imagesEnabled) return;
    generating = true;
    setError(genError, "");
    genBtn.disabled = true;
    genBtn.classList.add("opacity-50");
    genStatus.classList.replace("hidden", "flex");
    try {
      const data = await api(`/api/lore/${current.id}/images`, {
        method: "POST", body: JSON.stringify({ context: genInput.value.trim() }),
      });
      gallery.prepend(imageFigure(data.image));
      renderCount(data.entry.image_count);
      entryModal.dataset.dirty = "1";
      genInput.value = "";
    } catch (err) {
      setError(genError, err.message);
    } finally {
      generating = false;
      genBtn.disabled = false;
      genBtn.classList.remove("opacity-50");
      genStatus.classList.replace("flex", "hidden");
    }
  });

  document.getElementById("entry-delete").addEventListener("click", async () => {
    if (!current || !confirm(`Delete "${current.name}" and all its images? This cannot be undone.`)) return;
    try {
      await api(`/api/lore/${current.id}`, { method: "DELETE" });
      entryModal.dataset.dirty = "1";
      closeModal(entryModal);
    } catch (err) {
      setError(genError, err.message);
    }
  });

  // Edit entry (from the card's Edit button or the detail modal); saved via PUT /api/lore/<id>.
  const editModal = document.getElementById("edit-modal");
  const editForm = document.getElementById("edit-form");
  const editError = document.getElementById("edit-error");
  let editing = null;  // { id, reopen } while the edit modal is open

  async function openEdit(id, reopen = false) {
    try {
      const entry = await api(`/api/lore/${id}`);
      editing = { id: entry.id, reopen };
      setError(editError, "");
      document.getElementById("edit-category").value = entry.category;
      document.getElementById("edit-name").value = entry.name;
      document.getElementById("edit-desc").value = entry.short_desc;
      document.getElementById("edit-prompt").value = entry.visual_prompt_base;
      document.getElementById("edit-keywords").value = entry.keywords || "";
      document.getElementById("edit-long-desc").value = entry.long_desc || "";
      openModal(editModal);
      document.getElementById("edit-name").focus();
    } catch (err) {
      alert(err.message);
    }
  }

  grid.querySelectorAll("[data-edit-entry]").forEach((btn) => {
    btn.addEventListener("click", (e) => { e.stopPropagation(); openEdit(btn.dataset.editEntry); });
  });

  document.getElementById("entry-edit").addEventListener("click", () => {
    if (!current) return;
    const id = current.id;
    // Hide the detail modal without its close side effects; the page reloads after saving.
    entryModal.classList.add("hidden");
    openEdit(id, true);
  });

  editForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!editing) return;
    const saveBtn = document.getElementById("edit-save");
    const body = Object.fromEntries(new FormData(editForm).entries());
    saveBtn.disabled = true;
    try {
      const entry = await api(`/api/lore/${editing.id}`, { method: "PUT", body: JSON.stringify(body) });
      // Reload so card text, category tabs and the filtered grid reflect the change.
      const url = new URL(window.location.href);
      if (url.searchParams.get("category")) url.searchParams.set("category", entry.category);
      if (editing.reopen) url.searchParams.set("entry", entry.id); else url.searchParams.delete("entry");
      window.location.href = url.toString();
    } catch (err) {
      setError(editError, err.message);
      saveBtn.disabled = false;
    }
  });

  if (grid.dataset.openEntry) openEntry(grid.dataset.openEntry);
})();

// Show/hide password-type fields via [data-reveal="<input id>"] buttons.
document.querySelectorAll("[data-reveal]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const input = document.getElementById(btn.dataset.reveal);
    if (!input) return;
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    btn.textContent = show ? "Hide" : "Show";
  });
});
