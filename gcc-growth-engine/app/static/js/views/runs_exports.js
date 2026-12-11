import { api } from "../api.js";
import { clearEl, el, emptyStateCard, statusBadge } from "../components.js";

export async function renderRuns(root) {
  const card = el("div", "card");
  card.appendChild(el("div", "card-header")).appendChild(el("h2", "card-title", "Research & Pipeline Run History"));
  const data = await api.get("/api/v1/runs?page_size=25");

  if (!data.items.length) {
    card.appendChild(emptyStateCard("No runs recorded yet", "Start discovery, verification, or manual import to record durable run history."));
    root.appendChild(card);
    return;
  }

  const wrap = el("div", "table-wrap");
  const tbl = el("table");
  const head = el("tr");
  for (const h of ["Run ID", "Stage / Origin", "Started (UTC)", "Status", "Counts", "Tokens & Searches", "Error"]) {
    head.appendChild(el("th", "", h));
  }
  tbl.appendChild(head);

  for (const r of data.items) {
    const tr = el("tr");
    tr.appendChild(el("td", "mono", `#${r.id}`));
    const origin = (r.params && (r.params.source_origin || r.params.phase)) || "pipeline";
    tr.appendChild(el("td", "mono", origin));
    tr.appendChild(el("td", "kpi-meta", (r.started_at || "").slice(0, 19).replace("T", " ")));
    const tdSt = el("td");
    tdSt.appendChild(statusBadge(r.status));
    tr.appendChild(tdSt);
    tr.appendChild(el("td", "mono", `found=${r.found} ver=${r.verified} rej=${r.rejected} ct=${r.contacts_found}`));
    const searches = (r.params && r.params.usage && r.params.usage.web_search_requests) || 0;
    tr.appendChild(el("td", "mono", `in=${r.input_tokens} out=${r.output_tokens} search=${searches}`));
    tr.appendChild(el("td", "kpi-meta", r.error_message || "-"));
    tbl.appendChild(tr);
  }
  wrap.appendChild(tbl);
  card.appendChild(wrap);
  root.appendChild(card);
}

export async function renderExports(root) {
  const card = el("div", "card");
  card.appendChild(el("div", "card-header")).appendChild(el("h2", "card-title", "Submission & Review Exports"));
  card.appendChild(
    el(
      "p",
      "",
      "All CSV exports are neutralized against spreadsheet formula injection. Default outreach exports include only human-approved drafts."
    )
  );

  const actions = el("div", "toolbar");
  const mkDownload = (href, label, cls = "btn btn-primary") => {
    const a = el("a", cls, label);
    a.href = href;
    a.setAttribute("download", "");
    return a;
  };
  actions.append(
    mkDownload("/api/v1/exports/leads.csv", "Download Verified Leads (CSV)"),
    mkDownload("/api/v1/exports/outreach.csv", "Download Approved Outreach (CSV)"),
    mkDownload("/api/v1/exports/outreach.md", "Download Approved Outreach (Markdown)"),
    mkDownload("/api/v1/exports/outreach.csv?include_unapproved=true", "Review Export — Unapproved (CSV)", "btn btn-secondary"),
    mkDownload("/api/v1/exports/outreach.md?include_unapproved=true", "Review Export — Unapproved (MD)", "btn btn-secondary")
  );
  card.appendChild(actions);
  root.appendChild(card);
}
