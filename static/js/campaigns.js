import { api, handleSubmit, runAction, showMessage } from "./api.js";
import { setUpImport } from "./importer.js";
import { clearTotp, setUpTotp, showTotpStep } from "./totp.js";

const $ = (selector, root = document) => root.querySelector(selector);
const list = $("#campaign-list");
const status = $("#status");
const campaignDialog = $("#campaign-dialog");
const campaignForm = $("form", campaignDialog);
const securityDialog = $("#security-dialog");
const securityError = $(".error", securityDialog);
let editingSlug = null;

const run = (action) => runAction(status, action);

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
  field("mature").hidden = !campaign.mature;
  field("unavailable").hidden = campaign.available;

  action("play").href = `/play/${campaign.slug}`;
  action("play").hidden = !campaign.available;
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
  // The world of an existing campaign is changed on its map.
  $("#start-field").hidden = Boolean(campaign);
  if (campaign) {
    for (const name of ["display_name", "description", "system_tag"]) {
      campaignForm.elements[name].value = campaign[name];
    }
    campaignForm.elements.mature.checked = campaign.mature;
  }
  campaignDialog.showModal();
}

handleSubmit(campaignForm, $(".error", campaignForm), async (values) => {
  // A form leaves out a checkbox that is not checked.
  values.mature = campaignForm.elements.mature.checked;
  const { start, ...campaign } = values;
  if (editingSlug) {
    await api("PATCH", `/api/campaigns/${editingSlug}`, campaign);
  } else {
    campaign.world = start !== "none";
    campaign.start_terrain = campaign.world && start ? start : null;
    await api("POST", "/api/campaigns", campaign);
  }
  campaignDialog.close();
  await run(refresh);
});

$("#new-button").addEventListener("click", () => openCampaignDialog());

// --- Import -----------------------------------------------------------------

setUpImport({
  button: $("#import-button"),
  input: $("#import-file"),
  status,
  onImported: refresh,
});

// --- Two-factor authentication ----------------------------------------------

function clearSecurityDialog() {
  clearTotp();
  showMessage(securityError, "");
}

$("#security-button").addEventListener("click", () =>
  run(async () => {
    const { totp_enabled: enabled } = await api("GET", "/api/auth/status");
    clearSecurityDialog();
    showTotpStep(enabled ? "totp-disable" : "totp-start");
    securityDialog.showModal();
  }),
);
securityDialog.addEventListener("close", clearSecurityDialog);

setUpTotp(securityError);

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
