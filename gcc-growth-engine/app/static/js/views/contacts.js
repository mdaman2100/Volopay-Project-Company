import { api } from "../api.js";
import { clearEl, el, emptyStateCard, safeExternalLink, showToast, statusBadge } from "../components.js";

export async function renderContacts(root, ctx) {
  const settings = await api.get("/api/v1/settings/status");
  let confFilter = "";
  let reviewFilter = "";

  const card = el("div", "card");
  const hdr = el("div", "card-header");
  hdr.appendChild(el("h2", "card-title", "Finance Decision-Makers"));
  const refreshBtn = el("button", "btn btn-sm btn-primary", "Run Contact Lookup (Paid API)");
  refreshBtn.type = "button";
  refreshBtn.disabled = !settings.has_ai_credentials;
  if (!settings.has_ai_credentials) refreshBtn.title = "Requires ANTHROPIC_API_KEY and ANTHROPIC_MODEL";
  refreshBtn.addEventListener("click", async () => {
    try {
      const res = await api.post("/api/v1/research/contacts", { limit: 15 });
      showToast(`Contact job ${res.job_id} queued`);
      ctx.startJobPolling(res.job_id);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  hdr.appendChild(refreshBtn);
  card.appendChild(hdr);

  const toolbar = el("div", "toolbar");
  const fConf = el("div", "field");
  fConf.appendChild(el("label", "", "Confidence")).htmlFor = "ct-conf";
  const selConf = el("select", "select");
  selConf.id = "ct-conf";
  for (const [v, t] of [["", "All"], ["high", "high"], ["medium", "medium"], ["low", "low"], ["not_found", "not_found"]]) {
    const o = document.createElement("option");
    o.value = v;
    o.textContent = t;
    selConf.appendChild(o);
  }
  fConf.appendChild(selConf);

  const fRev = el("div", "field");
  fRev.appendChild(el("label", "", "Review Status")).htmlFor = "ct-rev";
  const selRev = el("select", "select");
  selRev.id = "ct-rev";
  for (const [v, t] of [["", "All"], ["pending", "pending"], ["approved", "approved"], ["rejected", "rejected"]]) {
    const o = document.createElement("option");
    o.value = v;
    o.textContent = t;
    selRev.appendChild(o);
  }
  fRev.appendChild(selRev);
  toolbar.append(fConf, fRev);
  card.appendChild(toolbar);

  const listHost = el("div");
  const detailHost = el("div");
  card.appendChild(listHost);
  root.appendChild(card);
  root.appendChild(detailHost);

  const loadList = async () => {
    const qs = new URLSearchParams();
    if (confFilter) qs.set("confidence", confFilter);
    if (reviewFilter) qs.set("review_status", reviewFilter);
    const data = await api.get(`/api/v1/contacts?${qs.toString()}`);
    clearEl(listHost);
    if (!data.items.length) {
      listHost.appendChild(
        emptyStateCard("No finance contacts yet", "Verify GCC triggers first, then run contact discovery.")
      );
      return;
    }

    const wrap = el("div", "table-wrap");
    const tbl = el("table");
    const head = el("tr");
    for (const h of ["Company", "Name / Placeholder", "Title & Employer", "Confidence", "Review", "Source", "Inspect"]) {
      head.appendChild(el("th", "", h));
    }
    tbl.appendChild(head);

    for (const item of data.items) {
      const tr = el("tr");
      tr.appendChild(el("td", "", item.company_name));
      tr.appendChild(el("td", "", item.full_name || "(role-only placeholder)"));
      tr.appendChild(el("td", "", `${item.title}${item.employer ? ` — ${item.employer}` : ""}`));
      const tdConf = el("td");
      tdConf.appendChild(statusBadge(item.confidence));
      tr.appendChild(tdConf);
      const tdRev = el("td");
      tdRev.appendChild(statusBadge(item.review_status));
      tr.appendChild(tdRev);
      const tdSrc = el("td");
      tdSrc.appendChild(safeExternalLink(item.source_url, "Evidence"));
      tr.appendChild(tdSrc);

      const tdAct = el("td");
      const btn = el("button", "btn btn-sm btn-secondary", "Review");
      btn.type = "button";
      btn.addEventListener("click", () => loadDetail(item.id));
      tdAct.appendChild(btn);
      tr.appendChild(tdAct);
      tbl.appendChild(tr);
    }
    wrap.appendChild(tbl);
    listHost.appendChild(wrap);
  };

  const loadDetail = async (contactId) => {
    const c = await api.get(`/api/v1/contacts/${contactId}`);
    clearEl(detailHost);
    const box = el("div", "card");
    box.appendChild(el("h2", "card-title", `${c.full_name || "Role-only Placeholder"} — ${c.title}`));
    box.appendChild(el("p", "", `Company: ${c.company_name} (${c.india_city || "India"}) | Scope: ${c.role_scope || "Unspecified"}`));
    box.appendChild(el("p", "", `Confidence Reason: ${c.confidence_reason || "N/A"}`));
    if (c.evidence_quote) {
      box.appendChild(el("p", "", `Evidence Excerpt: "${c.evidence_quote}"`));
    }
    if (c.source_url) {
      const p = el("p");
      p.appendChild(document.createTextNode("Source: "));
      p.appendChild(safeExternalLink(c.source_url, c.source_url));
      box.appendChild(p);
    }

    const revBar = el("div", "toolbar");
    const fNote = el("div", "field");
    fNote.appendChild(el("label", "", "Review Notes")).htmlFor = "ct-note";
    const inNote = el("input", "input");
    inNote.id = "ct-note";
    inNote.placeholder = "Reason for approval or rejection...";
    fNote.appendChild(inNote);

    const appBtn = el("button", "btn btn-primary", "Approve Contact");
    appBtn.type = "button";
    const rejBtn = el("button", "btn btn-danger", "Reject Contact");
    rejBtn.type = "button";

    const submit = async (decision) => {
      if (!inNote.value.trim()) {
        showToast("Review notes are required", true);
        return;
      }
      try {
        await api.post(`/api/v1/contacts/${c.id}/review`, { decision, notes: inNote.value.trim() });
        showToast(`Contact #${c.id} marked ${decision}`);
        await loadList();
        await loadDetail(c.id);
      } catch (err) {
        showToast(err.message, true);
      }
    };
    appBtn.addEventListener("click", () => submit("approved"));
    rejBtn.addEventListener("click", () => submit("rejected"));

    revBar.append(fNote, appBtn, rejBtn);
    box.appendChild(revBar);
    detailHost.appendChild(box);
  };

  selConf.addEventListener("change", () => { confFilter = selConf.value; loadList(); });
  selRev.addEventListener("change", () => { reviewFilter = selRev.value; loadList(); });
  await loadList();
}
