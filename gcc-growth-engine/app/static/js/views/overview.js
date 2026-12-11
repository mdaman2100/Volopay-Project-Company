import { api } from "../api.js";
import { el, emptyStateCard, renderBarGroup, statusBadge } from "../components.js";

export async function renderOverview(root, ctx) {
  const [summary, funnel, activity] = await Promise.all([
    api.get("/api/v1/dashboard/summary"),
    api.get("/api/v1/dashboard/funnel"),
    api.get("/api/v1/dashboard/activity?limit=10"),
  ]);

  const m = summary.metrics;
  const creds = summary.credentials;

  if (!creds.has_ai_credentials) {
    const banner = el("div", "alert alert-warn");
    banner.appendChild(
      el(
        "strong",
        "",
        "API credentials not configured: ",
      )
    );
    banner.appendChild(
      document.createTextNode(
        "Live AI discovery and generation are disabled. You can preview queries, import genuine Claude-assisted JSON research, run deterministic verification/scoring, and edit/approve manual drafts."
      )
    );
    root.appendChild(banner);
  }

  const kpiGrid = el("div", "grid-4");
  const kpis = [
    ["Discovered Companies", m.discovered_companies, `${m.pending_triggers} pending, ${m.needs_review_triggers} review`],
    ["Verified Companies", m.verified_companies, `${m.rejected_triggers} rejected triggers`],
    ["Named Finance Contacts", m.named_finance_contacts, `${m.qualified_leads} qualified leads`],
    ["Approved Outreach", m.approved_drafts, `${m.drafts_total} active drafts • ${m.total_runs} runs`],
  ];
  for (const [label, val, meta] of kpis) {
    const card = el("div", "kpi-card");
    card.appendChild(el("div", "kpi-label", label));
    card.appendChild(el("div", "kpi-value", String(val)));
    card.appendChild(el("div", "kpi-meta", meta));
    kpiGrid.appendChild(card);
  }
  root.appendChild(kpiGrid);

  const midGrid = el("div", "grid-2");

  // Funnel card
  const funnelCard = el("div", "card");
  const fHeader = el("div", "card-header");
  fHeader.appendChild(el("h2", "card-title", "Research Pipeline Funnel"));
  const quickBtn = el("button", "btn btn-sm btn-secondary", "Open Discovery / Import");
  quickBtn.type = "button";
  quickBtn.addEventListener("click", () => ctx.navigate("discovery"));
  fHeader.appendChild(quickBtn);
  funnelCard.appendChild(fHeader);
  if (m.discovered_companies === 0) {
    funnelCard.appendChild(
      emptyStateCard(
        "No research results yet",
        "Configure Claude credentials or import genuine research JSON to populate your workspace."
      )
    );
  } else {
    funnelCard.appendChild(renderBarGroup(funnel.stages));
  }
  midGrid.appendChild(funnelCard);

  // Distributions & Usage card
  const distCard = el("div", "card");
  distCard.appendChild(el("div", "card-header")).appendChild(
    el("h2", "card-title", "Lead Priority, Confidence & API Usage")
  );
  const p = summary.priority_distribution;
  distCard.appendChild(
    renderBarGroup([
      { label: "High Priority (6-8)", count: p.High || 0 },
      { label: "Medium Priority (4-5)", count: p.Medium || 0 },
      { label: "Low Priority (0-3)", count: p.Low || 0 },
    ])
  );
  const c = summary.contact_confidence_distribution;
  distCard.appendChild(el("hr"));
  distCard.appendChild(
    renderBarGroup([
      { label: "Contact High", count: c.high || 0 },
      { label: "Contact Medium", count: c.medium || 0 },
      { label: "Contact Low / Not Found", count: (c.low || 0) + (c.not_found || 0) },
    ])
  );
  const u = summary.usage;
  distCard.appendChild(
    el(
      "div",
      "kpi-meta mono",
      `Usage: in=${u.input_tokens}, out=${u.output_tokens}, searches=${u.web_search_requests}, api_calls=${u.api_requests}`
    )
  );
  midGrid.appendChild(distCard);
  root.appendChild(midGrid);

  // Bottom grid: Deliverables checklist + Recent activity
  const botGrid = el("div", "grid-2");
  const delivCard = el("div", "card");
  delivCard.appendChild(el("div", "card-header")).appendChild(
    el("h2", "card-title", "Assignment Deliverable Readiness")
  );
  const d = summary.deliverables;
  const rows = [
    ["Verified GCC Companies", `${d.verified_companies_current} / 10-15`, d.verified_companies_current >= 10],
    ["Named Finance Contacts", `${d.named_contacts_current}`, d.named_contacts_current >= 5],
    ["Approved First-Touch Drafts (2+ channels)", `${d.approved_first_touch_current} / 5 (${d.approved_first_touch_channels.join(", ") || "none"})`, d.approved_first_touch_current >= 5 && d.approved_first_touch_channels.length >= 2],
    ["Approved Day-5 Follow-up", `${d.approved_followup_current} / 1`, d.approved_followup_current >= 1],
    ["Approved Tally/Bank-Card Objection", `${d.approved_objection_current} / 1`, d.approved_objection_current >= 1],
  ];
  const dTable = el("table");
  for (const [label, progress, done] of rows) {
    const tr = el("tr");
    tr.appendChild(el("td", "", label));
    tr.appendChild(el("td", "mono", progress));
    const td = el("td");
    td.appendChild(statusBadge(done ? "approved" : "pending"));
    tr.appendChild(td);
    dTable.appendChild(tr);
  }
  delivCard.appendChild(dTable);
  botGrid.appendChild(delivCard);

  const actCard = el("div", "card");
  actCard.appendChild(el("div", "card-header")).appendChild(
    el("h2", "card-title", "Recent Research & Review Activity")
  );
  if (!activity.items.length) {
    actCard.appendChild(el("p", "kpi-meta", "No audit events recorded yet."));
  } else {
    const aTable = el("table");
    for (const item of activity.items.slice(0, 8)) {
      const tr = el("tr");
      tr.appendChild(el("td", "mono", item.stage));
      tr.appendChild(el("td", "", item.action));
      tr.appendChild(el("td", "kpi-meta", item.created_at.slice(0, 19).replace("T", " ")));
      aTable.appendChild(tr);
    }
    actCard.appendChild(aTable);
  }
  botGrid.appendChild(actCard);
  root.appendChild(botGrid);
}
