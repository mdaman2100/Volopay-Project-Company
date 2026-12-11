import { api } from "../api.js";
import { clearEl, el, emptyStateCard, safeExternalLink, statusBadge } from "../components.js";

export async function renderCompanies(root, ctx) {
  const filterState = {
    q: "",
    city: "",
    priority: "",
    verification_status: "",
    contact_confidence: "",
    sort_by: "score",
    sort_dir: "desc",
    page: 1,
  };

  const card = el("div", "card");
  const toolbar = el("div", "toolbar");

  const mkInput = (label, id, placeholder = "") => {
    const f = el("div", "field");
    f.appendChild(el("label", "", label)).htmlFor = id;
    const inp = el("input", "input");
    inp.id = id;
    inp.placeholder = placeholder;
    f.appendChild(inp);
    return [f, inp];
  };
  const mkSelect = (label, id, opts) => {
    const f = el("div", "field");
    f.appendChild(el("label", "", label)).htmlFor = id;
    const sel = el("select", "select");
    sel.id = id;
    for (const [val, text] of opts) {
      const o = document.createElement("option");
      o.value = val;
      o.textContent = text;
      sel.appendChild(o);
    }
    f.appendChild(sel);
    return [f, sel];
  };

  const [fQ, inQ] = mkInput("Search", "co-q", "Company, domain, contact...");
  const [fCity, inCity] = mkInput("City", "co-city", "e.g. Bengaluru");
  const [fPrio, selPrio] = mkSelect("Priority", "co-prio", [
    ["", "All"],
    ["High", "High"],
    ["Medium", "Medium"],
    ["Low", "Low"],
  ]);
  const [fVer, selVer] = mkSelect("Verification", "co-ver", [
    ["", "All"],
    ["verified", "verified"],
    ["pending", "pending"],
    ["needs_review", "needs_review"],
    ["rejected", "rejected"],
  ]);
  const [fConf, selConf] = mkSelect("Contact Conf", "co-conf", [
    ["", "All"],
    ["high", "high"],
    ["medium", "medium"],
    ["low", "low"],
    ["not_found", "not_found"],
  ]);
  const [fSort, selSort] = mkSelect("Sort", "co-sort", [
    ["score", "Score"],
    ["event_date", "Event Date"],
    ["name", "Name"],
    ["city", "City"],
  ]);

  const applyBtn = el("button", "btn btn-primary", "Filter");
  applyBtn.type = "button";
  toolbar.append(fQ, fCity, fPrio, fVer, fConf, fSort, applyBtn);
  card.appendChild(toolbar);

  const tableHost = el("div");
  const detailHost = el("div");
  card.appendChild(tableHost);
  root.appendChild(card);
  root.appendChild(detailHost);

  const loadList = async () => {
    const params = new URLSearchParams({
      sort_by: filterState.sort_by,
      sort_dir: filterState.sort_dir,
      page: String(filterState.page),
      page_size: "15",
    });
    if (filterState.q) params.set("q", filterState.q);
    if (filterState.city) params.set("city", filterState.city);
    if (filterState.priority) params.set("priority", filterState.priority);
    if (filterState.verification_status) params.set("verification_status", filterState.verification_status);
    if (filterState.contact_confidence) params.set("contact_confidence", filterState.contact_confidence);

    const data = await api.get(`/api/v1/companies?${params.toString()}`);
    clearEl(tableHost);
    if (!data.items.length) {
      const goBtn = el("button", "btn btn-secondary btn-sm", "Go to Discovery / Import");
      goBtn.type = "button";
      goBtn.addEventListener("click", () => ctx.navigate("discovery"));
      tableHost.appendChild(
        emptyStateCard("No companies match these filters", "Run discovery or import JSON records first.", goBtn)
      );
      return;
    }

    const wrap = el("div", "table-wrap");
    const tbl = el("table");
    const head = el("tr");
    for (const h of ["Company", "City", "Trigger", "Event Date", "Contact", "Conf", "Score", "Priority", "Status", "Source", "Details"]) {
      head.appendChild(el("th", "", h));
    }
    tbl.appendChild(head);

    for (const item of data.items) {
      const tr = el("tr");
      const tdName = el("td");
      tdName.appendChild(el("strong", "", item.name));
      tdName.appendChild(el("div", "kpi-meta mono", item.domain));
      tr.appendChild(tdName);
      tr.appendChild(el("td", "", item.india_city || "-"));
      tr.appendChild(el("td", "", item.trigger_summary || "-"));
      tr.appendChild(el("td", "mono", item.event_date || "null"));
      tr.appendChild(el("td", "", item.contact_name ? `${item.contact_name} (${item.contact_title})` : item.contact_title));

      const tdConf = el("td");
      tdConf.appendChild(statusBadge(item.contact_confidence));
      tr.appendChild(tdConf);

      tr.appendChild(el("td", "mono", `${item.score}/8`));
      const tdPrio = el("td");
      tdPrio.appendChild(statusBadge(item.priority));
      tr.appendChild(tdPrio);

      const tdVer = el("td");
      tdVer.appendChild(statusBadge(item.verification_status));
      tr.appendChild(tdVer);

      const tdSrc = el("td");
      tdSrc.appendChild(safeExternalLink(item.source_url, "Source"));
      tr.appendChild(tdSrc);

      const tdAct = el("td");
      const viewBtn = el("button", "btn btn-sm btn-secondary", "Inspect");
      viewBtn.type = "button";
      viewBtn.addEventListener("click", () => loadCompanyDetail(item.id));
      tdAct.appendChild(viewBtn);
      tr.appendChild(tdAct);
      tbl.appendChild(tr);
    }
    wrap.appendChild(tbl);
    tableHost.appendChild(wrap);

    const pager = el("div", "toolbar");
    const prev = el("button", "btn btn-sm btn-secondary", "Prev");
    prev.type = "button";
    prev.disabled = filterState.page <= 1;
    const next = el("button", "btn btn-sm btn-secondary", "Next");
    next.type = "button";
    next.disabled = filterState.page * 15 >= data.total;
    prev.addEventListener("click", () => { filterState.page -= 1; loadList(); });
    next.addEventListener("click", () => { filterState.page += 1; loadList(); });
    pager.append(prev, el("span", "kpi-meta", `Page ${data.page} • Total ${data.total}`), next);
    tableHost.appendChild(pager);
  };

  const loadCompanyDetail = async (companyId) => {
    const d = await api.get(`/api/v1/companies/${companyId}`);
    clearEl(detailHost);
    const box = el("div", "card");
    const hdr = el("div", "card-header");
    hdr.appendChild(el("h2", "card-title", `${d.company.name} (${d.company.domain}) — Evidence & Score Breakdown`));
    const draftBtn = el("button", "btn btn-sm btn-primary", "Open in Outreach");
    draftBtn.type = "button";
    draftBtn.addEventListener("click", () => ctx.navigate("outreach", { companyId }));
    hdr.appendChild(draftBtn);
    box.appendChild(hdr);

    box.appendChild(el("p", "", `Why now: ${d.company.why_now || "Not scored yet."}`));

    if (d.score && d.score.score_breakdown) {
      const b = d.score.score_breakdown;
      box.appendChild(
        el(
          "p",
          "mono",
          `Score: ${d.score.total_score}/8 (${d.score.priority}) | recency=${b.recency_points}, city=${b.verified_city_points}, contact=${b.contact_confidence_points}, scale=${b.scale_signal_points} | rule=${d.score.rule_version} (as_of=${d.score.as_of_date})`
        )
      );
    }

    const split = el("div", "split-pane");
    const trigBox = el("div");
    trigBox.appendChild(el("h3", "card-title", "Trigger Evidence"));
    for (const t of d.triggers) {
      const p = el("div", "alert alert-info");
      p.appendChild(statusBadge(t.verification_status));
      p.appendChild(document.createTextNode(` [${t.event_date || "null"}] ${t.summary} — `));
      p.appendChild(safeExternalLink(t.source_url, "Original Source"));
      trigBox.appendChild(p);
    }
    split.appendChild(trigBox);

    const contBox = el("div");
    contBox.appendChild(el("h3", "card-title", "Contacts & Drafts"));
    for (const c of d.contacts) {
      const p = el("div", "alert");
      p.appendChild(statusBadge(c.confidence));
      p.appendChild(document.createTextNode(` ${c.full_name || "(role-only)"} — ${c.title} [${c.review_status}] `));
      if (c.source_url) p.appendChild(safeExternalLink(c.source_url, "Evidence"));
      contBox.appendChild(p);
    }
    contBox.appendChild(el("div", "kpi-meta", `Related drafts: ${d.drafts.length} | Audit entries: ${d.review_history.length}`));
    split.appendChild(contBox);
    box.appendChild(split);
    detailHost.appendChild(box);
  };

  applyBtn.addEventListener("click", () => {
    filterState.q = inQ.value.trim();
    filterState.city = inCity.value.trim();
    filterState.priority = selPrio.value;
    filterState.verification_status = selVer.value;
    filterState.contact_confidence = selConf.value;
    filterState.sort_by = selSort.value;
    filterState.page = 1;
    loadList();
  });

  await loadList();
}
