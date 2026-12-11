# 15-Minute Live Modification Guide — GCC Growth Engine

Quick reference for the follow-up live modification exercise. Every scenario maps to the exact file, setting or function, and verification test command.

---

## 1. Change Research Window from 60 Days to 30 Days
- **Config / Runtime Override:** `.env` -> `WINDOW_DAYS=30` (validated in `Settings` inside `app/config.py`, lines 50–95).
- **CLI Override (No file edit needed):**
  ```powershell
  .\.venv\Scripts\python.exe -m app.discover --dry-run --window-days 30
  ```
- **Dashboard:** Discovery & Import view -> *Window (days)* input (`app/static/js/views/discovery.js`).
- **Scoring/Verification Impact:** `calculate_date_window()` in `app/services/query_builder.py` and Check E in `app/services/verification.py`.
- **Verify:** `.\.venv\Scripts\python.exe -m pytest tests/test_config.py tests/test_verification.py -v`

## 2. Change Target Cities
- **Config / Aliases:** `TARGET_CITIES` and `CITY_ALIASES` in `app/config.py` (lines 18–60).
- **CLI Override:**
  ```powershell
  .\.venv\Scripts\python.exe -m app.discover --dry-run --cities "Bengaluru,Hyderabad,Ahmedabad"
  ```
- **Location Evidence Matching:** `_INDIA_CITIES_AND_STATES` in `app/services/evidence_extractor.py`.
- **Verify:** `.\.venv\Scripts\python.exe -m pytest tests/test_config.py tests/test_query_builder.py -v`

## 3. Modify Lead Scoring Weights
- **Function & Rule Version:** `score_company_lead()` and `SCORING_RULE_VERSION` in `app/services/lead_scoring.py` (lines 18, 156–250).
  - Current weights (max 8): Recency `0–14d (+3) / 15–30d (+2) / 31+d (+0)`, Verified City `(+2)`, Contact Confidence `high (+2) / medium (+1) / low|not_found (+0)`, Verified Headcount/Investment `(+1)`.
  - Thresholds: `High (6–8)`, `Medium (4–5)`, `Low (0–3)`.
- **Schema Check:** Remember to update `total_score CHECK (total_score <= ...)` in `schema.sql` and `app/schemas.py` (`CompanyRecord.score`) if maximum exceeds `8`.
- **Verify:** `.\.venv\Scripts\python.exe -m pytest tests/test_lead_scoring.py -v` and `.\.venv\Scripts\python.exe -m app.score --limit 20`

## 4. Change Target Finance Roles
- **Prompt:** `prompts/contact-discovery.md` (target titles list).
- **Deterministic Verifier Regexes:** `_BUYER_FINANCE_TITLE_RE`, `_NON_BUYER_ROLE_RE`, `_GLOBAL_ONLY_CFO_RE` in `app/services/contact_verification.py` (lines 20–52).
- **Verify:** `.\.venv\Scripts\python.exe -m pytest tests/test_contact_verification.py -v`

## 5. Adjust Outreach Channel Allocation (e.g., 4 Emails + 1 LinkedIn)
- **Selector Logic:** `DEFAULT_CHANNEL_ALLOCATION` and `select_qualified_leads()` in `app/services/outreach_context.py`.
- **Prompt & Length Checks:** `prompts/outreach.md` and `fact_check_draft()` in `app/services/fact_checker.py`.
- **CLI Override:** `.\.venv\Scripts\python.exe -m app.outreach --company-id 7 --channel linkedin`
- **Verify:** `.\.venv\Scripts\python.exe -m pytest tests/test_outreach.py tests/test_fact_checker.py -v`

## 6. Add a Deterministic Verification Rule
- **Implementation:** Add check helper in `app/services/evidence_extractor.py` and wire Check H inside `verify_single_trigger()` in `app/services/verification.py` (returning `needs_review` or `rejected` with an explicit `reason_code`).
- **Human Review Guard:** Add blocking reason codes to `blocking_auto` inside `review_verification_record()` in `app/services/dashboard_service.py` (lines 590–602) if human override should be forbidden.
- **Verify:** `.\.venv\Scripts\python.exe -m pytest tests/test_verification.py tests/test_api_phase6.py -v`

## 7. Change Export Columns
- **Leads CSV Export:** `build_leads_csv_string()` (`fieldnames` + row mapping, always wrapped in `sanitize_csv_cell()`) in `app/services/dashboard_service.py` (lines 1011–1075).
- **Outreach CSV / Markdown Export:** `export_outreach_drafts()` in `app/services/exporter.py` (lines 101–210).
- **Verify:** `.\.venv\Scripts\python.exe -m pytest tests/test_outreach.py tests/test_api_phase6.py -v`
