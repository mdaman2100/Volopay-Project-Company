import { api } from "../api.js";
import { clearEl, el, openConfirmModal, showToast, statusBadge } from "../components.js";

export async function renderDiscovery(root, ctx) {
  const cfg = await api.get("/api/v1/research/config");
  const hasCreds = Boolean(cfg.has_ai_credentials);

  if (!hasCreds) {
    const warn = el("div", "alert alert-warn");
    warn.appendChild(el("strong", "", "Live AI execution disabled: "));
    warn.appendChild(
      document.createTextNode(
        "Configure ANTHROPIC_API_KEY and ANTHROPIC_MODEL in .env and restart to run Claude discovery, or use Manual / Claude-Assisted JSON Import below."
      )
    );
    root.appendChild(warn);
  }

  // Controls Card
  const ctrlCard = el("div", "card");
  ctrlCard.appendChild(el("div", "card-header")).appendChild(
    el("h2", "card-title", "Discovery & Pipeline Controls")
  );

  const toolbar = el("div", "toolbar");
  const fWin = el("div", "field");
  fWin.appendChild(el("label", "", "Window (days)")).htmlFor = "disc-window";
  const inWin = el("input", "input");
  inWin.id = "disc-window";
  inWin.type = "number";
  inWin.min = "1";
  inWin.max = "365";
  inWin.value = String(cfg.run_config.window_days);
  fWin.appendChild(inWin);

  const fCand = el("div", "field");
  fCand.appendChild(el("label", "", "Max Candidates")).htmlFor = "disc-cand";
  const inCand = el("input", "input");
  inCand.id = "disc-cand";
  inCand.type = "number";
  inCand.min = "1";
  inCand.max = "100";
  inCand.value = String(cfg.run_config.max_candidates);
  fCand.appendChild(inCand);

  const fSearch = el("div", "field");
  fSearch.appendChild(el("label", "", "Max Web Searches")).htmlFor = "disc-search";
  const inSearch = el("input", "input");
  inSearch.id = "disc-search";
  inSearch.type = "number";
  inSearch.min = "1";
  inSearch.max = "50";
  inSearch.value = String(cfg.run_config.max_web_searches);
  fSearch.appendChild(inSearch);

  toolbar.append(fWin, fCand, fSearch);
  ctrlCard.appendChild(toolbar);

  // City checkboxes
  const cityLabel = el("div", "field");
  cityLabel.appendChild(el("label", "", "Target Indian Cities"));
  const cityGrid = el("div", "city-grid");
  const cityChecks = [];
  for (const city of cfg.target_cities) {
    const chip = el("label", "city-chip");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = true;
    cb.value = city;
    cityChecks.push(cb);
    chip.append(cb, document.createTextNode(city));
    cityGrid.appendChild(chip);
  }
  cityLabel.appendChild(cityGrid);
  ctrlCard.appendChild(cityLabel);

  const selectedCities = () =>
    cityChecks.filter((c) => c.checked).map((c) => c.value).join(",");

  const btnRow = el("div", "topbar-actions");
  btnRow.classList.add("toolbar");
  const dryBtn = el("button", "btn btn-secondary", "Preview Dry-Run Queries");
  dryBtn.type = "button";

  const discBtn = el("button", "btn btn-primary", "Run Discovery (Paid API)");
  discBtn.type = "button";
  discBtn.disabled = !hasCreds;
  if (!hasCreds) discBtn.title = "Requires ANTHROPIC_API_KEY and ANTHROPIC_MODEL in .env";

  const pipeBtn = el("button", "btn btn-primary", "Run Full Pipeline (Paid API)");
  pipeBtn.type = "button";
  pipeBtn.disabled = !hasCreds;
  if (!hasCreds) pipeBtn.title = "Requires ANTHROPIC_API_KEY and ANTHROPIC_MODEL in .env";

  const verifyBtn = el("button", "btn btn-secondary", "Run Verification (Free)");
  verifyBtn.type = "button";

  const scoreBtn = el("button", "btn btn-secondary", "Run Lead Scoring (Free)");
  scoreBtn.type = "button";

  btnRow.append(dryBtn, discBtn, pipeBtn, verifyBtn, scoreBtn);
  ctrlCard.appendChild(btnRow);

  const scopeInfo = el(
    "div",
    "kpi-meta",
    `Estimated scope: ${cfg.date_window.start_date} to ${cfg.date_window.end_date} (${cfg.research_timezone}), bounded to max ${cfg.run_config.max_web_searches} web searches and ${cfg.run_config.max_api_requests} API requests.`
  );
  ctrlCard.appendChild(scopeInfo);

  const previewBox = el("div", "card hidden");
  ctrlCard.appendChild(previewBox);
  root.appendChild(ctrlCard);

  dryBtn.addEventListener("click", async () => {
    try {
      const cities = encodeURIComponent(selectedCities() || cfg.target_cities.join(","));
      const data = await api.get(
        `/api/v1/research/config?window_days=${Number(inWin.value)}&cities=${cities}`
      );
    clearEl(previewBox);
    previewBox.classList.remove("hidden");
    previewBox.appendChild(
      el("strong", "", `Dry-Run Window: ${data.date_window.start_date} to ${data.date_window.end_date}`)
    );
      const ul = document.createElement("ol");
      for (const q of data.queries) {
        const li = el("li", "mono", `[${q.signal_category}] ${q.query}`);
        ul.appendChild(li);
      }
      previewBox.appendChild(ul);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  const triggerJob = (endpoint, title, msg, payload) => {
    openConfirmModal({
      title,
      message: msg,
      confirmLabel: "Start Job",
      onConfirm: async () => {
        const res = await api.post(endpoint, payload);
        showToast(`Job ${res.job_id} queued`);
        ctx.startJobPolling(res.job_id);
      },
    });
  };

  discBtn.addEventListener("click", () =>
    triggerJob(
      "/api/v1/research/discover",
      "Confirm Paid Discovery Run",
      `Run Claude web-search discovery for up to ${inCand.value} candidates and ${inSearch.value} searches?`,
      {
        window_days: Number(inWin.value),
        max_candidates: Number(inCand.value),
        max_web_searches: Number(inSearch.value),
        cities: selectedCities(),
      }
    )
  );

  pipeBtn.addEventListener("click", () =>
    triggerJob(
      "/api/v1/research/pipeline",
      "Confirm Full Pipeline Run",
      "Run Discovery -> Verification -> Contacts -> Scoring? Paid API calls will be bounded by your .env limits.",
      {
        window_days: Number(inWin.value),
        max_candidates: Number(inCand.value),
        max_web_searches: Number(inSearch.value),
        cities: selectedCities(),
        include_contacts: true,
      }
    )
  );

  verifyBtn.addEventListener("click", async () => {
    const res = await api.post("/api/v1/research/verify", { limit: 50 });
    showToast(`Verification job ${res.job_id} queued`);
    ctx.startJobPolling(res.job_id);
  });

  scoreBtn.addEventListener("click", async () => {
    const res = await api.post("/api/v1/research/score", { limit: 50 });
    showToast(`Scoring job ${res.job_id} queued`);
    ctx.startJobPolling(res.job_id);
  });

  // Manual / Claude-Assisted JSON Import Card
  const importCard = el("div", "card");
  const impHeader = el("div", "card-header");
  impHeader.appendChild(el("h2", "card-title", "Manual / Claude-Assisted JSON Import (No Paid API)"));
  const tmplBtn = el("button", "btn btn-sm btn-secondary", "Load JSON Template");
  tmplBtn.type = "button";
  impHeader.appendChild(tmplBtn);
  importCard.appendChild(impHeader);

  const infoAlert = el("div", "alert alert-info");
  infoAlert.textContent =
    "All imported candidates are validated strictly and stored with verification_status = pending until independent Phase 3 source verification. Imported scores or verified flags are rejected.";
  importCard.appendChild(infoAlert);

  const originRow = el("div", "toolbar");
  const fOrigin = el("div", "field");
  fOrigin.appendChild(el("label", "", "Import Provenance")).htmlFor = "imp-origin";
  const selOrigin = el("select", "select");
  selOrigin.id = "imp-origin";
  for (const optVal of ["claude_assisted_import", "manual_import"]) {
    const opt = document.createElement("option");
    opt.value = optVal;
    opt.textContent = optVal;
    selOrigin.appendChild(opt);
  }
  fOrigin.appendChild(selOrigin);
  originRow.appendChild(fOrigin);
  importCard.appendChild(originRow);

  const jsonArea = el("textarea", "textarea mono");
  jsonArea.id = "imp-json";
  jsonArea.placeholder = "Paste JSON matching the template (with candidates array)...";
  importCard.appendChild(jsonArea);

  const impActions = el("div", "toolbar");
  const previewImpBtn = el("button", "btn btn-secondary", "Preview & Validate Import");
  previewImpBtn.type = "button";
  const commitImpBtn = el("button", "btn btn-primary", "Confirm & Commit Import");
  commitImpBtn.type = "button";
  commitImpBtn.disabled = true;
  impActions.append(previewImpBtn, commitImpBtn);
  importCard.appendChild(impActions);

  const impResultBox = el("div");
  importCard.appendChild(impResultBox);
  root.appendChild(importCard);

  tmplBtn.addEventListener("click", async () => {
    const res = await api.get("/api/v1/research/import/template");
    jsonArea.value = JSON.stringify(res.template, null, 2);
    commitImpBtn.disabled = true;
    showToast("Template loaded");
  });

  const parseImportInput = () => {
    const parsed = JSON.parse(jsonArea.value);
    const candidates = Array.isArray(parsed) ? parsed : parsed.candidates;
    if (!Array.isArray(candidates) || !candidates.length) {
      throw new Error("JSON must contain a non-empty 'candidates' array");
    }
    return {
      source_origin: selOrigin.value,
      research_date: parsed.research_date || null,
      candidates,
    };
  };

  previewImpBtn.addEventListener("click", async () => {
    try {
      const req = parseImportInput();
      const res = await api.post("/api/v1/research/import", { ...req, confirm: false });
      renderImportPreview(impResultBox, res);
      commitImpBtn.disabled = res.accepted_count === 0;
    } catch (err) {
      showToast(err.message || "Invalid JSON input", true);
    }
  });

  commitImpBtn.addEventListener("click", () => {
    openConfirmModal({
      title: "Confirm Research Import",
      message: "Commit accepted candidates to SQLite as pending verification?",
      confirmLabel: "Commit Candidates",
      onConfirm: async () => {
        const req = parseImportInput();
        const res = await api.post("/api/v1/research/import", { ...req, confirm: true });
        renderImportPreview(impResultBox, res);
        commitImpBtn.disabled = true;
        showToast(`Imported ${res.accepted_count} pending candidates (Run #${res.run_id})`);
      },
    });
  });
}

function renderImportPreview(container, res) {
  clearEl(container);
  container.appendChild(
    el(
      "p",
      "",
      `Submitted: ${res.total_submitted} | Accepted (pending): ${res.accepted_count} | Duplicate: ${res.duplicate_count} | Rejected: ${res.rejected_count}`
    )
  );
  const wrap = el("div", "table-wrap");
  const tbl = el("table");
  const thead = el("tr");
  for (const h of ["#", "Company", "Domain", "City", "Date", "Status", "Reason"]) {
    thead.appendChild(el("th", "", h));
  }
  tbl.appendChild(thead);
  for (const item of res.items) {
    const tr = el("tr");
    tr.appendChild(el("td", "mono", String(item.index + 1)));
    tr.appendChild(el("td", "", item.company));
    tr.appendChild(el("td", "mono", item.domain));
    tr.appendChild(el("td", "", item.india_city));
    tr.appendChild(el("td", "mono", item.event_date || "null"));
    const tdSt = el("td");
    tdSt.appendChild(statusBadge(item.status === "accepted" ? "pending" : item.status));
    tr.appendChild(tdSt);
    tr.appendChild(el("td", "kpi-meta", item.reason || item.review_flags.join(", ") || "ready"));
    tbl.appendChild(tr);
  }
  wrap.appendChild(tbl);
  container.appendChild(wrap);
}
