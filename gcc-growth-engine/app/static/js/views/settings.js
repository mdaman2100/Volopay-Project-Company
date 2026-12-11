import { api } from "../api.js";
import { el, statusBadge } from "../components.js";

export async function renderSettings(root) {
  const s = await api.get("/api/v1/settings/status");

  const card = el("div", "card");
  card.appendChild(el("div", "card-header")).appendChild(
    el("h2", "card-title", "Runtime Configuration & Credential Readiness")
  );

  const rows = [
    ["Application Version", s.app_version],
    ["Environment & Binding", `${s.app_env} (${s.app_host}:${s.app_port})`],
    ["Database Health", `${s.database_health} (schema v${s.schema_version ?? "?"})`],
    ["API Key Configured", s.api_key_configured ? "Yes (masked)" : "No"],
    ["Active AI Provider", s.ai_provider || "(none — offline / Mode B)"],
    ["Anthropic Model ID", s.anthropic_model || "(not configured)"],
    ["Gemini Model ID", s.gemini_model || "(not configured)"],
    ["Research Timezone", s.research_timezone],
    ["Dynamic Window Days", String(s.window_days)],
    ["Limits (Candidates / Searches / API Reqs)", `${s.max_candidates} / ${s.max_web_searches} / ${s.max_api_requests}`],
    ["Output Token Cap & Timeout", `${s.max_output_tokens} tokens / ${s.request_timeout}s`],
    ["Target Cities", (s.target_cities || []).join(", ")],
    ["Auth & Deployment Scope", s.auth_limitation],
  ];

  const tbl = el("table");
  for (const [k, v] of rows) {
    const tr = el("tr");
    tr.appendChild(el("td", "", k));
    const td = el("td", "mono");
    if (k === "Database Health") {
      td.appendChild(statusBadge(s.database_health));
      td.appendChild(document.createTextNode(` (schema v${s.schema_version ?? "?"})`));
    } else if (k === "API Key Configured") {
      td.appendChild(statusBadge(s.api_key_configured ? "ok" : "needs_review"));
      td.appendChild(document.createTextNode(` ${v}`));
    } else {
      td.textContent = v;
    }
    tr.appendChild(td);
    tbl.appendChild(tr);
  }
  card.appendChild(tbl);
  root.appendChild(card);

  const guide = el("div", "card");
  guide.appendChild(el("h2", "card-title", "Configuring Anthropic or Gemini Credentials Safely"));
  guide.appendChild(
    el(
      "p",
      "",
      "For security, .env editing is disabled in the browser UI. In gcc-growth-engine/.env, set either ANTHROPIC_API_KEY + ANTHROPIC_MODEL or free-tier GEMINI_API_KEY + GEMINI_MODEL (e.g. gemini-2.5-flash), and restart uvicorn."
    )
  );
  root.appendChild(guide);
}
