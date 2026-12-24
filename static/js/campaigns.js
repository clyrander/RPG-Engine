import { api, handleSubmit, showMessage } from "./api.js";

const $ = (selector, root = document) => root.querySelector(selector);
const list = $("#campaign-list");
const status = $("#status");
const campaignDialog = $("#campaign-dialog");
const campaignForm = $("form", campaignDialog);
const securityDialog = $("#security-dialog");
const securityError = $(".error", securityDialog);
let editingSlug = null;

/** Run a page-level action, reporting failures in the status line. */
async function run(action) {
  showMessage(status, "");
  try {
    await action();
  } catch (error) {
    if (error.status === 401) location.assign("/login");
    else showMessage(status, error.message);
  }
}

// --- Campaign list ----------------------------------------------------------

function renderCampaign(campaign) {
  const item = $("#campaign-template").content.cloneNode(true);
  const field = (name) => $(`[data-field="${name}"]`, item);
  const action = (name) => $(`[data-action="${name}"]`, item);

  // textContent only: imported names and descriptions are untrusted.
  field("name").textContent = campaign.display_name;
  field("slug").textContent = campaign.slug;
  field("system").textContent = campaign.system_tag;
  showMessage(field("description"), campaign.description);
  field("unavailable").hidden = campaign.available;

  action("edit").addEventListener("click", () => openCampaignDialog(campaign));
  action("export").href = `/api/campaigns/${campaign.slug}/export`;
  action("export").hidden = !campaign.available;
  action("delete").addEventListener("click", () => {
    if (!confirm(`Move "${campaign.display_name}" to the trash?`)) return;
    run(async () => {
      await api("DELETE", `/api/campaigns/${campaign.slug}`);
      await refresh();
    });
  });
  return item;
}

async function refresh() {
  const campaigns = await api("GET", "/api/campaigns");
  list.replaceChildren(...campaigns.map(renderCampaign));
  $("#empty").hidden = campaigns.length > 0;
}

// --- Create and edit --------------------------------------------------------

function openCampaignDialog(campaign = null) {
  editingSlug = campaign?.slug ?? null;
  campaignForm.reset();
  showMessage($(".error", campaignForm), "");
  $("h2", campaignForm).textContent = campaign ? "Edit campaign" : "New campaign";
  if (campaign) {
    for (const name of ["display_name", "description", "system_tag"]) {
      campaignForm.elements[name].value = campaign[name];
    }
  }
  campaignDialog.showModal();
}

handleSubmit(campaignForm, $(".error", campaignForm), async (values) => {
  if (editingSlug) await api("PATCH", `/api/campaigns/${editingSlug}`, values);
  else await api("POST", "/api/campaigns", values);
  campaignDialog.close();
  await run(refresh);
});

$("#new-button").addEventListener("click", () => openCampaignDialog());

// --- Import -----------------------------------------------------------------

$("#import-button").addEventListener("click", () => $("#import-file").click());
$("#import-file").addEventListener("change", (event) => {
  const [file] = event.target.files;
  event.target.value = "";
  if (!file) return;
  run(async () => {
    const button = $("#import-button");
    button.disabled = true;
    showMessage(status, `Importing ${file.name}…`);
    try {
      const campaign = await api("POST", "/api/campaigns/import", file);
      await refresh();
      showMessage(status, `Imported "${campaign.display_name}" as ${campaign.slug}.`);
    } finally {
      button.disabled = false;
    }
  });
});

// --- Two-factor authentication ----------------------------------------------

function showSecurityStep(id) {
  for (const step of ["totp-start", "totp-confirm", "totp-codes", "totp-disable"]) {
    $(`#${step}`).hidden = step !== id;
  }
}

function clearSecurityDialog() {
  for (const form of securityDialog.querySelectorAll("form")) form.reset();
  $("#totp-qr").removeAttribute("src");
  $("#totp-secret").textContent = "";
  $("#totp-codes pre").textContent = "";
  showMessage(securityError, "");
}

$("#security-button").addEventListener("click", () =>
  run(async () => {
    const { totp_enabled: enabled } = await api("GET", "/api/auth/status");
    clearSecurityDialog();
    showSecurityStep(enabled ? "totp-disable" : "totp-start");
    securityDialog.showModal();
  }),
);
securityDialog.addEventListener("close", clearSecurityDialog);

handleSubmit($("#totp-start"), securityError, async (values) => {
  const { secret, qr_svg: qr } = await api("POST", "/api/auth/totp/setup", values);
  $("#totp-qr").src = qr;
  $("#totp-secret").textContent = secret;
  showSecurityStep("totp-confirm");
});

handleSubmit($("#totp-confirm"), securityError, async (values) => {
  const { recovery_codes: codes } = await api("POST", "/api/auth/totp/confirm", values);
  $("#totp-codes pre").textContent = codes.join("\n");
  showSecurityStep("totp-codes");
});

handleSubmit($("#totp-disable"), securityError, async (values) => {
  await api("POST", "/api/auth/totp/disable", values);
  securityDialog.close();
  showMessage(status, "Two-factor authentication is off.");
});

// --- Page -------------------------------------------------------------------

for (const button of document.querySelectorAll("[data-close]")) {
  button.addEventListener("click", () => button.closest("dialog").close());
}

$("#logout-button").addEventListener("click", () =>
  run(async () => {
    await api("POST", "/api/auth/logout");
    location.assign("/login");
  }),
);

run(refresh);
