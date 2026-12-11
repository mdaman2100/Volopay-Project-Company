import { api } from "../api.js";
import { clearEl, el, emptyStateCard, safeExternalLink, showToast, statusBadge } from "../components.js";

export async function renderOutreach(root, ctx, routeParams = {}) {
  const [settings, companiesRes] = await Promise.all([
    api.get("/api/v1/settings/status"),
    api.get("/api/v1/companies?verification_status=verified&page_size=50"),
  ]);
  const hasCreds = Boolean(settings.has_ai_credentials);
  const verifiedCompanies = companiesRes.items || [];

  const notice = el("div", "alert alert-info");
  notice.textContent =
    "Drafts only: No automated Send, Schedule, or Publish capability exists. Editing any draft invalidates prior approval and triggers deterministic fact-checking.";
  root.appendChild(notice);

  // Top action card (AI generation + Manual draft creation)
  const topCard = el("div", "card");
  const hdr = el("div", "card-header");
  hdr.appendChild(el("h2", "card-title", "Outreach Generation & Manual Authoring"));
  const genBtn = el("button", "btn btn-sm btn-primary", "Generate 5 AI Drafts (Paid API)");
  genBtn.type = "button";
  genBtn.disabled = !hasCreds;
  if (!hasCreds) genBtn.title = "Requires ANTHROPIC_API_KEY and ANTHROPIC_MODEL";
  genBtn.addEventListener("click", async () => {
    try {
      const res = await api.post("/api/v1/drafts/generate", { limit: 5 });
      showToast(`Generated ${res.counts.generated}, reused ${res.counts.reused_existing}`);
      await loadDrafts();
    } catch (err) {
      showToast(err.message, true);
    }
  });
  hdr.appendChild(genBtn);
  topCard.appendChild(hdr);

  // Manual draft authoring form (works without paid API!)
  const form = el("div", "toolbar");
  const fCo = el("div", "field");
  fCo.appendChild(el("label", "", "Verified Company")).htmlFor = "man-co";
  const selCo = el("select", "select");
  selCo.id = "man-co";
  for (const co of verifiedCompanies) {
    const o = document.createElement("option");
    o.value = String(co.id);
    o.textContent = `${co.name} (${co.india_city || "India"})`;
    if (routeParams.companyId && Number(routeParams.companyId) === co.id) o.selected = true;
    selCo.appendChild(o);
  }
  fCo.appendChild(selCo);

  const fCh = el("div", "field");
  fCh.appendChild(el("label", "", "Channel")).htmlFor = "man-ch";
  const selCh = el("select", "select");
  selCh.id = "man-ch";
  for (const c of ["email", "linkedin"]) {
    const o = document.createElement("option");
    o.value = c;
    o.textContent = c;
    selCh.appendChild(o);
  }
  fCh.appendChild(selCh);

  const fKind = el("div", "field");
  fKind.appendChild(el("label", "", "Draft Type")).htmlFor = "man-kind";
  const selKind = el("select", "select");
  selKind.id = "man-kind";
  for (const [k, lbl] of [["first", "First Touch"], ["followup", "Day-5 Follow-up"], ["objection", "Tally/Bank-Cards Objection"]]) {
    const o = document.createElement("option");
    o.value = k;
    o.textContent = lbl;
    selKind.appendChild(o);
  }
  fKind.appendChild(selKind);

  const fSubj = el("div", "field");
  fSubj.appendChild(el("label", "", "Email Subject (max 8 words)")).htmlFor = "man-subj";
  const inSubj = el("input", "input");
  inSubj.id = "man-subj";
  fSubj.appendChild(inSubj);

  form.append(fCo, fCh, fKind, fSubj);
  topCard.appendChild(form);

  const manBody = el("textarea", "textarea");
  manBody.id = "man-body";
  manBody.placeholder = "Author a manual evidence-grounded draft (60-100 words for email, 35-60 for LinkedIn)...";
  topCard.appendChild(manBody);

  const manFoot = el("div", "toolbar");
  const createBtn = el("button", "btn btn-secondary", "Create & Fact-Check Manual Draft");
  createBtn.type = "button";
  createBtn.disabled = verifiedCompanies.length === 0;
  createBtn.addEventListener("click", async () => {
    try {
      const created = await api.post("/api/v1/drafts/manual", {
        company_id: Number(selCo.value),
        channel: selCh.value,
        kind: selKind.value,
        subject: selCh.value === "email" ? inSubj.value.trim() || null : null,
        body: manBody.value,
      });
      showToast(`Created draft #${created.id} (fact_check=${created.fact_check_status})`);
      manBody.value = "";
      inSubj.value = "";
      await loadDrafts(created.id);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  manFoot.appendChild(createBtn);
  topCard.appendChild(manFoot);
  root.appendChild(topCard);

  // Drafts list + Workspace split pane
  const listCard = el("div", "card");
  listCard.appendChild(el("div", "card-header")).appendChild(el("h2", "card-title", "Draft Queue & Review Workspace"));
  const draftsHost = el("div");
  const editorHost = el("div");
  listCard.appendChild(draftsHost);
  root.appendChild(listCard);
  root.appendChild(editorHost);

  const loadDrafts = async (selectId = null) => {
    const data = await api.get("/api/v1/drafts?page_size=50");
    clearEl(draftsHost);
    if (!data.items.length) {
      draftsHost.appendChild(
        emptyStateCard("No outreach drafts yet", "Verify at least one company first, then generate AI drafts or author a manual draft above.")
      );
      return;
    }

    const wrap = el("div", "table-wrap");
    const tbl = el("table");
    const head = el("tr");
    for (const h of ["ID", "Company", "Channel / Type", "Contact", "Fact-Check", "Lifecycle", "Ver", "Open"]) {
      head.appendChild(el("th", "", h));
    }
    tbl.appendChild(head);

    for (const d of data.items) {
      const tr = el("tr");
      tr.appendChild(el("td", "mono", `#${d.id}`));
      tr.appendChild(el("td", "", d.company_name));
      tr.appendChild(el("td", "mono", `${d.channel} / ${d.kind}${d.relative_timing_days ? ` (day ${d.relative_timing_days})` : ""}`));
      tr.appendChild(el("td", "", d.contact_name || "(role-only)"));
      const tdFc = el("td");
      tdFc.appendChild(statusBadge(d.fact_check_status));
      tr.appendChild(tdFc);
      const tdLc = el("td");
      tdLc.appendChild(statusBadge(d.lifecycle_status));
      tr.appendChild(tdLc);
      tr.appendChild(el("td", "mono", `v${d.version}`));
      const tdBtn = el("td");
      const openBtn = el("button", "btn btn-sm btn-secondary", "Edit / Review");
      openBtn.type = "button";
      openBtn.addEventListener("click", () => loadEditor(d.id));
      tdBtn.appendChild(openBtn);
      tr.appendChild(tdBtn);
      tbl.appendChild(tr);
    }
    wrap.appendChild(tbl);
    draftsHost.appendChild(wrap);

    if (selectId) {
      await loadEditor(selectId);
    }
  };

  const loadEditor = async (draftId) => {
    const d = await api.get(`/api/v1/drafts/${draftId}`);
    clearEl(editorHost);

    const card = el("div", "card");
    const hdrRow = el("div", "card-header");
    hdrRow.appendChild(
      el("h2", "card-title", `Draft #${d.id} (v${d.version}) — ${d.company_name} [${d.channel}/${d.kind}]`)
    );
    const badgeWrap = el("div", "topbar-actions");
    badgeWrap.append(statusBadge(d.fact_check_status), statusBadge(d.lifecycle_status));
    hdrRow.appendChild(badgeWrap);
    card.appendChild(hdrRow);

    if (d.kind === "followup") {
      card.appendChild(el("p", "alert alert-info", `Day-${d.relative_timing_days || 5} relative follow-up linked to Parent Draft #${d.parent_draft_id || "-"}. Never claims prior delivery.`));
    }
    if (d.kind === "objection") {
      card.appendChild(el("p", "alert alert-info", 'Objection Scenario: "We already use bank cards and Tally. We are fine."'));
    }

    const split = el("div", "split-pane");
    // Left: Editor
    const left = el("div");
    let edSubj = null;
    if (d.channel === "email") {
      const fS = el("div", "field");
      fS.appendChild(el("label", "", "Subject")).htmlFor = "ed-subj";
      edSubj = el("input", "input");
      edSubj.id = "ed-subj";
      edSubj.value = d.subject || "";
      fS.appendChild(edSubj);
      left.appendChild(fS);
    }

    const fB = el("div", "field");
    fB.appendChild(el("label", "", "Message Body")).htmlFor = "ed-body";
    const edBody = el("textarea", "textarea");
    edBody.id = "ed-body";
    edBody.value = d.body;
    fB.appendChild(edBody);
    left.appendChild(fB);

    const wordCounter = el("div", "kpi-meta mono");
    const updateCount = () => {
      const words = edBody.value.trim() ? edBody.value.trim().split(/\s+/).length : 0;
      wordCounter.textContent = `Words: ${words} | Characters: ${edBody.value.length}`;
    };
    edBody.addEventListener("input", updateCount);
    updateCount();
    left.appendChild(wordCounter);

    const actRow = el("div", "toolbar");
    const saveBtn = el("button", "btn btn-secondary btn-sm", "Save New Version");
    saveBtn.type = "button";
    const fcBtn = el("button", "btn btn-secondary btn-sm", "Run Fact-Check");
    fcBtn.type = "button";
    const appBtn = el("button", "btn btn-primary btn-sm", "Approve Draft");
    appBtn.type = "button";
    appBtn.disabled = d.fact_check_status === "failed";
    const rejBtn = el("button", "btn btn-danger btn-sm", "Reject");
    rejBtn.type = "button";
    const copyBtn = el("button", "btn btn-secondary btn-sm", "Copy Text");
    copyBtn.type = "button";
    const regenBtn = el("button", "btn btn-secondary btn-sm", "Regenerate (AI)");
    regenBtn.type = "button";
    regenBtn.disabled = !hasCreds;

    saveBtn.addEventListener("click", async () => {
      try {
        const res = await api.patch(`/api/v1/drafts/${d.id}`, {
          subject: edSubj ? edSubj.value : null,
          body: edBody.value,
          reason: "Edited in dashboard",
        });
        showToast(`Saved v${res.draft.version} (approval reset)`);
        await loadDrafts(res.draft.id);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    fcBtn.addEventListener("click", async () => {
      try {
        const res = await api.post(`/api/v1/drafts/${d.id}/fact-check`, {});
        showToast(`Fact-check: ${res.recheck.fact_check.status}`);
        await loadDrafts(d.id);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    appBtn.addEventListener("click", async () => {
      try {
        await api.post(`/api/v1/drafts/${d.id}/approve`, { reason: "Approved in dashboard" });
        showToast(`Draft #${d.id} approved`);
        await loadDrafts(d.id);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    rejBtn.addEventListener("click", async () => {
      try {
        await api.post(`/api/v1/drafts/${d.id}/reject`, { reason: "Rejected during human review" });
        showToast(`Draft #${d.id} rejected`);
        await loadDrafts(d.id);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    copyBtn.addEventListener("click", async () => {
      try {
        const text = edSubj ? `Subject: ${edSubj.value}\n\n${edBody.value}` : edBody.value;
        await navigator.clipboard.writeText(text);
        showToast("Copied draft to clipboard");
      } catch (err) {
        showToast(err.message || "Clipboard copy failed", true);
      }
    });
    regenBtn.addEventListener("click", async () => {
      try {
        const res = await api.post(`/api/v1/drafts/${d.id}/regenerate`, {});
        showToast("Regenerated draft");
        await loadDrafts(res.drafts[0]?.draft_id || d.id);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    actRow.append(saveBtn, fcBtn, appBtn, rejBtn, copyBtn, regenBtn);
    left.appendChild(actRow);
    split.appendChild(left);

    // Right: Evidence & Fact-check panel + Version History
    const right = el("div");
    right.appendChild(el("h3", "card-title", "Evidence & Fact-Check Results"));
    const evBox = el("div", "alert alert-info");
    evBox.appendChild(document.createTextNode(`Trigger (${d.event_date || "null"}): ${d.trigger_summary} — `));
    evBox.appendChild(safeExternalLink(d.trigger_source_url, "Source"));
    right.appendChild(evBox);

    const issues = (d.fact_check_details && d.fact_check_details.issues) || [];
    if (!issues.length) {
      right.appendChild(el("p", "kpi-meta", "All deterministic fact checks passed."));
    } else {
      for (const iss of issues) {
        const p = el("div", `alert ${iss.severity === "fail" ? "alert-warn" : ""}`);
        p.textContent = `[${iss.reason_code}] ${iss.claim} — ${iss.correction_suggestion}`;
        right.appendChild(p);
      }
    }

    if (d.versions && d.versions.length) {
      right.appendChild(el("h3", "card-title", "Version History"));
      for (const v of d.versions) {
        const row = el("div", "kpi-meta mono", `v${v.version} (#${v.id}) • ${v.fact_check_status} • ${v.lifecycle_status} • ${v.model_id}`);
        right.appendChild(row);
      }
    }

    split.appendChild(right);
    card.appendChild(split);
    editorHost.appendChild(card);
  };

  await loadDrafts();
}
