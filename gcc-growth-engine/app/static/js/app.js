import { api } from "./api.js";
import { clearEl, el, showToast, statusBadge } from "./components.js";
import { renderOverview } from "./views/overview.js";
import { renderDiscovery } from "./views/discovery.js";
import { renderCompanies } from "./views/companies.js";
import { renderVerification } from "./views/verification.js";
import { renderContacts } from "./views/contacts.js";
import { renderOutreach } from "./views/outreach.js";
import { renderExports, renderRuns } from "./views/runs_exports.js";
import { renderSettings } from "./views/settings.js";

const VIEWS = {
  overview: { title: "Growth Overview", sub: "India GCC Intelligence & Evidence Pipeline", render: renderOverview },
  discovery: { title: "Discovery & Import", sub: "Dynamic Queries, Live Search & Safe JSON Import", render: renderDiscovery },
  companies: { title: "Companies & Leads", sub: "Ranked GCC Targets with Evidence & Score Breakdown", render: renderCompanies },
  verification: { title: "Verification Queue", sub: "Independent Source Checks & Human Review", render: renderVerification },
  contacts: { title: "Finance Contacts", sub: "India Finance Decision-Makers & Confidence", render: renderContacts },
  outreach: { title: "Outreach Workspace", sub: "Evidence-Grounded Drafts, Fact-Checking & Approval", render: renderOutreach },
  runs: { title: "Run History", sub: "Durable Execution Logs, Counts & Token Usage", render: renderRuns },
  exports: { title: "Exports", sub: "Formula-Safe CSV & Markdown Deliverables", render: renderExports },
  settings: { title: "Settings & Readiness", sub: "Non-Sensitive Config & Credential Status", render: renderSettings },
};

let currentView = "overview";
let currentParams = {};
let pollTimer = null;

async function refreshCredentialPill() {
  const pill = document.getElementById("cred-status-pill");
  if (!pill) return;
  try {
    const s = await api.get("/api/v1/settings/status");
    const activeLabel = s.ai_provider ? `${s.ai_provider}: ${s.active_model}` : s.anthropic_model;
    pill.textContent = s.has_ai_credentials ? `AI Ready (${activeLabel})` : "API Credentials Not Set";
    pill.className = `status-badge ${s.has_ai_credentials ? "badge-success" : "badge-warn"}`;
  } catch {
    pill.textContent = "Status Unavailable";
    pill.className = "status-badge badge-danger";
  }
}

async function pollJob(jobId) {
  const banner = document.getElementById("active-job-banner");
  if (!banner) return;
  try {
    const job = await api.get(`/api/v1/jobs/${jobId}`);
    clearEl(banner);
    banner.classList.remove("hidden");

    const left = el("div", "", `Job ${job.id} (${job.job_type}) • Stage: ${job.current_stage} — ${job.progress_message}`);
    const right = el("div", "topbar-actions");
    right.appendChild(statusBadge(job.status));

    if (job.status === "queued" || job.status === "running") {
      const cancelBtn = el("button", "btn btn-sm btn-danger", "Cancel");
      cancelBtn.type = "button";
      cancelBtn.addEventListener("click", async () => {
        await api.post(`/api/v1/jobs/${job.id}/cancel`, {});
        showToast("Cooperative cancellation requested");
      });
      right.appendChild(cancelBtn);
      banner.append(left, right);
      pollTimer = setTimeout(() => pollJob(jobId), 1200);
    } else {
      const dismissBtn = el("button", "btn btn-sm btn-secondary", "Dismiss");
      dismissBtn.type = "button";
      dismissBtn.addEventListener("click", () => banner.classList.add("hidden"));
      right.appendChild(dismissBtn);
      banner.append(left, right);
      showToast(`Job ${job.id} finished (${job.status})`, job.status === "failed");
      await navigate(currentView, currentParams);
    }
  } catch (err) {
    banner.classList.add("hidden");
  }
}

function startJobPolling(jobId) {
  if (pollTimer) clearTimeout(pollTimer);
  pollJob(jobId);
}

async function navigate(viewName, params = {}) {
  const meta = VIEWS[viewName] || VIEWS.overview;
  currentView = VIEWS[viewName] ? viewName : "overview";
  currentParams = params;

  document.getElementById("page-title").textContent = meta.title;
  document.getElementById("page-subtitle").textContent = meta.sub;
  for (const btn of document.querySelectorAll("#sidebar-nav .nav-item")) {
    btn.classList.toggle("active", btn.dataset.view === currentView);
  }
  document.getElementById("sidebar").classList.remove("open");

  const workspace = document.getElementById("workspace");
  clearEl(workspace);
  workspace.appendChild(el("div", "kpi-meta", "Loading..."));

  try {
    clearEl(workspace);
    await meta.render(workspace, { navigate, startJobPolling }, params);
  } catch (err) {
    clearEl(workspace);
    workspace.appendChild(el("div", "alert alert-warn", `Failed to load view: ${err.message}`));
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  for (const btn of document.querySelectorAll("#sidebar-nav .nav-item")) {
    btn.addEventListener("click", () => navigate(btn.dataset.view));
  }
  document.getElementById("quick-new-research-btn").addEventListener("click", () => navigate("discovery"));
  document.getElementById("mobile-menu-btn").addEventListener("click", () => {
    document.getElementById("sidebar").classList.toggle("open");
  });

  await refreshCredentialPill();
  await navigate("overview");

  // Resume polling if an active job is already running
  try {
    const jobs = await api.get("/api/v1/jobs?limit=1");
    const latest = jobs.items && jobs.items[0];
    if (latest && (latest.status === "queued" || latest.status === "running")) {
      startJobPolling(latest.id);
    }
  } catch {
    // ignore initial job poll errors
  }
});
