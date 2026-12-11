import { api } from "../api.js";
import { clearEl, el, emptyStateCard, safeExternalLink, showToast, statusBadge } from "../components.js";

export async function renderVerification(root) {
  let currentStatus = "";

  const card = el("div", "card");
  const toolbar = el("div", "toolbar");
  const fStatus = el("div", "field");
  fStatus.appendChild(el("label", "", "Status Filter")).htmlFor = "ver-status";
  const sel = el("select", "select");
  sel.id = "ver-status";
  for (const [v, t] of [
    ["", "All"],
    ["pending", "pending"],
    ["needs_review", "needs_review"],
    ["verified", "verified"],
    ["rejected", "rejected"],
  ]) {
    const o = document.createElement("option");
    o.value = v;
    o.textContent = t;
    sel.appendChild(o);
  }
  fStatus.appendChild(sel);
  toolbar.appendChild(fStatus);
  card.appendChild(toolbar);

  const listHost = el("div");
  const detailHost = el("div");
  card.appendChild(listHost);
  root.appendChild(card);
  root.appendChild(detailHost);

  const loadList = async () => {
    const qs = currentStatus ? `?status=${encodeURIComponent(currentStatus)}` : "";
    const data = await api.get(`/api/v1/verification${qs}`);
    clearEl(listHost);
    if (!data.items.length) {
      listHost.appendChild(emptyStateCard("No verification records", "Discover or import triggers first."));
      return;
    }

    const wrap = el("div", "table-wrap");
    const tbl = el("table");
    const head = el("tr");
    for (const h of ["ID", "Company", "AI Summary", "Date", "Status", "Reason Codes", "Checked At", "Actions"]) {
      head.appendChild(el("th", "", h));
    }
    tbl.appendChild(head);

    for (const item of data.items) {
      const tr = el("tr");
      tr.appendChild(el("td", "mono", `#${item.id}`));
      tr.appendChild(el("td", "", `${item.company_name} (${item.source_origin})`));
      tr.appendChild(el("td", "", item.summary));
      tr.appendChild(el("td", "mono", item.event_date || "null"));
      const tdSt = el("td");
      tdSt.appendChild(statusBadge(item.verification_status));
      tr.appendChild(tdSt);
      tr.appendChild(el("td", "mono", (item.reason_codes || []).join(", ") || item.rejection_reason || "-"));
      tr.appendChild(el("td", "kpi-meta", item.checked_at ? item.checked_at.slice(0, 19) : "pending"));

      const tdAct = el("td");
      const inspBtn = el("button", "btn btn-sm btn-secondary", "Inspect / Review");
      inspBtn.type = "button";
      inspBtn.addEventListener("click", () => loadDetail(item.id));
      tdAct.appendChild(inspBtn);
      tr.appendChild(tdAct);
      tbl.appendChild(tr);
    }
    wrap.appendChild(tbl);
    listHost.appendChild(wrap);
  };

  const loadDetail = async (triggerId) => {
    const d = await api.get(`/api/v1/verification/${triggerId}`);
    clearEl(detailHost);
    const box = el("div", "card");
    const hdr = el("div", "card-header");
    hdr.appendChild(el("h2", "card-title", `Trigger #${d.id} — ${d.company_name}`));
    const recheckBtn = el("button", "btn btn-sm btn-secondary", "Re-verify Source");
    recheckBtn.type = "button";
    recheckBtn.addEventListener("click", async () => {
      try {
        await api.post(`/api/v1/verification/${d.id}/recheck`, {});
        showToast(`Trigger #${d.id} re-verified`);
        await loadList();
        await loadDetail(d.id);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    hdr.appendChild(recheckBtn);
    box.appendChild(hdr);

    box.appendChild(el("p", "", `Original AI Summary: ${d.summary}`));
    box.appendChild(el("p", "", `Original AI Quote: "${d.evidence_quote}"`));
    const srcP = el("p");
    srcP.appendChild(document.createTextNode("Source: "));
    srcP.appendChild(safeExternalLink(d.source_url, d.source_url));
    box.appendChild(srcP);

    const parsed = d.verify_notes_parsed || {};
    if (parsed.checks) {
      box.appendChild(el("h3", "card-title", "Automated Checks (A-G)"));
      const pre = el("pre", "mono", JSON.stringify(parsed.checks, null, 2));
      box.appendChild(pre);
    }
    if (parsed.deduplication && parsed.deduplication.is_duplicate) {
      box.appendChild(el("p", "alert alert-warn", `Duplicate info: ${parsed.deduplication.notes}`));
    }
    if (parsed.human_review) {
      box.appendChild(
        el("p", "alert alert-info", `Human review (${parsed.human_review.decision}): ${parsed.human_review.notes}`)
      );
    }

    const revForm = el("div", "toolbar");
    const fDec = el("div", "field");
    fDec.appendChild(el("label", "", "Human Review Decision")).htmlFor = "rev-dec";
    const selDec = el("select", "select");
    selDec.id = "rev-dec";
    for (const v of ["needs_review", "verified", "rejected"]) {
      const o = document.createElement("option");
      o.value = v;
      o.textContent = v;
      selDec.appendChild(o);
    }
    fDec.appendChild(selDec);

    const fNote = el("div", "field");
    fNote.appendChild(el("label", "", "Review Notes (Required)")).htmlFor = "rev-note";
    const inNote = el("input", "input");
    inNote.id = "rev-note";
    inNote.placeholder = "Document evidence reason...";
    fNote.appendChild(inNote);

    const saveBtn = el("button", "btn btn-primary", "Submit Human Review");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", async () => {
      if (!inNote.value.trim()) {
        showToast("Review notes are required", true);
        return;
      }
      try {
        await api.post(`/api/v1/verification/${d.id}/review`, {
          decision: selDec.value,
          notes: inNote.value.trim(),
        });
        showToast("Human review saved");
        await loadList();
        await loadDetail(d.id);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    revForm.append(fDec, fNote, saveBtn);
    box.appendChild(revForm);
    detailHost.appendChild(box);
  };

  sel.addEventListener("change", () => {
    currentStatus = sel.value;
    loadList();
  });

  await loadList();
}
