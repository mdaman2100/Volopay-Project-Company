# Architecture — GCC Growth Engine

## Pipeline Overview
The MVP follows a staged, evidence-first pipeline (implemented incrementally across Phases 1–7):

1. **Discovery (Phase 2)**: Claude searches for recent Indian GCC setup/expansion announcements within `WINDOW_DAYS`, outputting untrusted `DiscoveryCandidate` records.
2. **Independent Verification (Phase 3)**: Safe HTTP fetcher checks `source_url` (blocking private/loopback/link-local/unsafe redirects) and verifies trigger quotes and dates, producing `VerifiedTrigger` records.
3. **Contact Intelligence & Scoring (Phase 4)**: Identifies India finance leaders (`FinanceContact`) with mandatory evidence URLs and calculates transparent `CompanyRecord.score`.
4. **Outreach Generation & Fact-Checking (Phase 5)**: Drafts personalized first-touch, 5-day follow-up, and objection replies (`OutreachDraft`) strictly grounded in stored evidence; human review required before approval.
5. **Local Dashboard & Export (Phase 6)**: FastAPI serves a Vanilla HTML/CSS/JS review UI, CSV export, and audit history.

## Module Responsibilities
- **Phase 1**:
  - `app/config.py`: Typed Pydantic `Settings`, `.env` loading, path resolution, city alias normalization, and deferred AI credential enforcement (`require_ai_credentials`).
  - `app/db.py`: `sqlite3` connection management (`PRAGMA foreign_keys=ON`, WAL mode, `busy_timeout=5000`), explicit `transaction()` context manager, idempotent `init_db()`, schema version tracking (`schema_migrations`), and read-only `check_db_health()`.
  - `app/schemas.py`: Strict Pydantic v2 contracts (`extra="forbid"`, no silent coercion, word-count limits, URL/ISO date/UTC timestamp checks, AI vs. verified separation).
  - `app/logging_config.py`: UTC structured logging with severity and `stage` context.
  - `app/main.py`: FastAPI `create_app()` with lifespan DB init, sanitized error handlers, `GET /`, and `GET /health`.
- **Phase 2**:
  - `app/services/usage_tracker.py`: Tracks input/output/cache tokens, web search count, API requests, retries, and conservative failure accounting; enforces per-run limits.
  - `app/services/query_builder.py`: Computes inclusive `[start_date, end_date]` window in `RESEARCH_TIMEZONE` (`Asia/Kolkata`) and generates 8–10 city-aware, exclusion-guided search queries.
  - `app/services/claude_client.py`: Reusable Anthropic SDK client (`web_search_20250305`, `output_config` JSON schema, `Retry-After` + jitter backoff, `pause_turn`/`max_tokens` handling, citation extraction).
  - `app/services/discovery.py`: Orchestrates prompt rendering (`prompts/discovery.md`), candidate validation, citation grounding, non-company domain rejection, deduplication, incremental SQLite persistence (`verification_status='pending'`), and raw archiving (`data/raw/<run_id>/`).
  - `app/discover.py`: CLI entry point (`--dry-run` and live discovery runs).
- **Phase 3**:
  - `app/services/source_fetcher.py`: SSRF-safe HTTPX fetcher (`follow_redirects=False`, DNS validation + `PinningSyncBackend` DNS-rebinding defense, size/concurrency/retry caps, paywall/CAPTCHA/soft-404 detection, per-run cache).
  - `app/services/evidence_extractor.py`: BeautifulSoup4 + JSON-LD/Open Graph extractor stripping scripts, hidden nodes, cookie banners, and prompt-injection strings.
  - `app/services/deduplication.py`: Query-preserving URL canonicalizer, source authority ranker, and cross-publication same-event/conflict detector.
  - `app/services/verification.py`: Deterministic Checks A–G engine promoting triggers to `verified`, `rejected`, or `needs_review` with structured `verify_notes`, `audit_logs`, and run count synchronization.
  - `app/verify.py`: CLI entry point (`--dry-run`, `--run-id`, `--limit`, `--force`).
- **Phase 4**:
  - `app/services/contact_verification.py`: Independent contact validation (name, employer/subsidiary, buyer finance title, India/GCC scope, current role vs former/outdated) assigning `high`/`medium`/`low`/`not_found`.
  - `app/services/contact_discovery.py`: Bounded Claude web-search lookup for verified-trigger companies only (`prompts/contact-discovery.md`), protecting approved contacts and caching recent lookups.
  - `app/services/why_now.py`: Deterministic, hypothesis-framed Why-Now rationale grounded in verified trigger evidence.
  - `app/services/lead_scoring.py`: Pure 0–8 scoring (`recency +3/+2/+0`, `verified city +2`, `contact confidence +2/+1/+0`, `verified headcount/investment +1`) and stable ranking stored in `companies` + `company_scores`.
  - `app/people.py` & `app/score.py`: CLIs for contact research and deterministic scoring.
- **Phase 5**:
  - `data/product_knowledge.json` & `app/services/product_knowledge.py`: Source-grounded Volopay capabilities and disallowed claim patterns (blocks unverified Tally integration/ROI claims).
  - `app/services/outreach_context.py`: Qualified lead selector (up to 5 distinct companies, >=2 channels) and minimal evidence-ID context builder.
  - `app/services/fact_checker.py`: Deterministic verification of subject/body against stored evidence, dates, cities, numbers, recipient identity, Tally claims, and length/CTA rules.
  - `app/services/outreach_generator.py`: Bounded generation (`prompts/outreach.md`, no web search) for first-touch, day-5 follow-up, and Tally/bank-card objection drafts with at-most-once regeneration.
  - `app/services/draft_manager.py` & `app/services/exporter.py` & `app/outreach.py`: Versioned draft lifecycle, mandatory human review, approval invalidation on edits/evidence drift, and formula-safe CSV/Markdown exports (never sends outreach).
- **Phase 6**:
  - `app/api/dependencies.py` & `app/api/routers/*`: Versioned `/api/v1` REST endpoints (`dashboard`, `research`, `companies`, `verification`, `contacts`, `outreach`, `jobs`, `exports`, `settings`).
  - `app/services/job_manager.py`: Bounded single-worker background job manager (`queued`, `running`, `completed`, `partially_completed`, `failed`, `cancelled`) with SQLite durability and duplicate-run prevention.
  - `app/services/research_import.py`: Preview-validated structured JSON import (`manual_import` / `claude_assisted_import`) forcing `pending` status.
  - `app/services/dashboard_service.py`: DB-backed metrics, funnel, filtering/pagination, manual review guards, manual drafting, and formula-safe leads CSV.
  - `app/static/*`: Zero-dependency Vanilla HTML5/CSS3/JS dashboard (`index.html`, `styles.css`, `api.js`, `components.js`, `app.js`, `views/*`) rendered safely via `textContent` under strict CSP and local Host/Origin/CSRF middleware.

## Database Relationships
- `companies` (1) -> (N) `triggers` (unique `(company_id, source_url)` preserves multiple distinct triggers per company while deduplicating identical URLs)
- `runs` (1) -> (N) `triggers` (`ON DELETE RESTRICT`)
- `companies` (1) -> (N) `contacts` (`ON DELETE CASCADE`; named contacts require `source_url`; `not_found` forbids `full_name` and `profile_url`)
- `companies` (1) -> (N) `drafts`, `triggers` (1) -> (N) `drafts`, `contacts` (0..1) -> (N) `drafts`
- `runs` (0..1) -> (N) `audit_logs`

## Implemented v1 REST API Endpoints
- Overview: `GET /api/v1/dashboard/summary`, `/funnel`, `/activity`
- Research & Mode B Import: `GET /api/v1/research/config`, `/import/template`; `POST /api/v1/research/import`, `/import-contacts`, `/discover`, `/verify`, `/contacts`, `/score`, `/pipeline`
- Companies: `GET /api/v1/companies`, `/{id}`, `/{id}/evidence`, `/{id}/contacts`, `/{id}/score`
- Verification & Contacts: `GET/POST /api/v1/verification`, `/{id}/recheck`, `/{id}/review`; `GET/POST /api/v1/contacts`, `/{id}/review`
- Outreach: `GET/POST/PATCH /api/v1/drafts`, `/manual`, `/generate`, `/{id}/follow-up`, `/{id}/objection`, `/{id}/regenerate`, `/{id}/fact-check`, `/{id}/approve`, `/{id}/reject`
- Jobs, Runs, Exports & Settings: `GET/POST /api/v1/jobs/{id}`, `/{id}/cancel`; `GET /api/v1/runs`, `/{id}`; `GET /api/v1/exports/leads.csv`, `/outreach.csv`, `/outreach.md`; `GET /api/v1/settings/status`
