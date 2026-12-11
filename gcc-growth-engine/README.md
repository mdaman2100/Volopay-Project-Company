# GCC Growth Engine

Local-first growth intelligence MVP for identifying newly established or expanding Global Capability Centres (GCCs) in India, verifying trigger evidence, identifying finance decision-makers, and preparing human-reviewed outreach for Volopay.

## Prerequisites
- Python 3.11+ (verified on Python 3.12)
- `pip` / `venv`
- Optional for future AI phases: an `ANTHROPIC_API_KEY` and explicit `ANTHROPIC_MODEL`

## Setup

### Windows (PowerShell)
```powershell
cd gcc-growth-engine
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

### Linux / macOS (bash)
```bash
cd gcc-growth-engine
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

## Environment Variables
Configured in `.env` (see `.env.example`):

| Variable | Default | Description |
|---|---|---|
| `APP_ENV` | `development` | `development`, `test`, `staging`, or `production` |
| `APP_HOST` | `127.0.0.1` | Bind host (keep localhost-only) |
| `APP_PORT` | `8000` | HTTP port (`1`–`65535`) |
| `DATABASE_PATH` | `data/growth.db` | SQLite path (relative to repo root or absolute) |
| `ANTHROPIC_API_KEY` | *(empty)* | Optional; Anthropic API key for Mode A live AI operations |
| `ANTHROPIC_MODEL` | *(empty)* | Explicit Claude model ID when using Anthropic |
| `GEMINI_API_KEY` | *(empty)* | Optional free-tier Google AI Studio key for live AI discovery/drafting |
| `GEMINI_MODEL` | *(empty)* | Explicit Gemini model ID (e.g. `gemini-2.5-flash`) when using Gemini |
| `WINDOW_DAYS` | `60` | Dynamic lookback window in days (`> 0`) |
| `MAX_COMPANIES` | `15` | Target max companies per run (`> 0`) |
| `MAX_CANDIDATES` | `25` | Candidate cap per run (`> 0`) |
| `MAX_WEB_SEARCHES` | `10` | Search budget per run (`> 0`) |
| `MAX_API_REQUESTS` | `4` | API request cap per run (`> 0`) |
| `MAX_OUTPUT_TOKENS` | `4096` | Token cap per AI response (`> 0`) |
| `REQUEST_TIMEOUT` | `20` | HTTP timeout in seconds (`> 0`) |
| `MAX_RETRIES` | `2` | Bounded retry count (`>= 0`) |
| `WEB_SEARCH_TOOL_TYPE` | `web_search_20250305` | Anthropic web search tool version |
| `RESEARCH_TIMEZONE` | `Asia/Kolkata` | IANA timezone used for dynamic date-window calculation |
| `FETCH_MAX_BYTES` | `2097152` | Max response body bytes during source verification |
| `FETCH_MAX_REDIRECTS` | `5` | Max validated HTTP redirect hops |
| `FETCH_CONCURRENCY` | `4` | Bounded concurrent fetch semaphore |
| `CONTACT_MAX_SEARCHES_PER_COMPANY` | `3` | Max web searches per company in contact discovery |
| `CONTACT_RECENCY_DAYS` | `30` | Reuse recent contact evidence within this window |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `TARGET_CITIES` | `Bengaluru,Hyderabad,Pune,Chennai,Delhi NCR,Ahmedabad,Kochi,Mumbai` | Non-empty city list (aliases like `Bangalore`, `Gurgaon` normalized) |

## Database Initialization
```bash
python -c "from app.config import get_settings; from app.db import init_db; s = get_settings(); print('Schema version:', init_db(s.database_path))"
```
The FastAPI lifespan hook also runs `init_db()` idempotently on startup without overwriting existing data.

## Discovery CLI (Phase 2)
```bash
# Preview dynamic date window and generated queries without API calls
python -m app.discover --dry-run

# Run bounded live discovery (requires ANTHROPIC_API_KEY and ANTHROPIC_MODEL in .env)
python -m app.discover --window-days 60 --max-candidates 25
python -m app.discover --cities Pune,Hyderabad --max-candidates 10
```
All discovered candidates are persisted with `verification_status = 'pending'` until Phase 3 verification.

## Independent Verification CLI (Phase 3)
```bash
# List eligible triggers without network calls or DB mutations
python -m app.verify --dry-run

# Verify pending/needs_review triggers deterministically (no LLM calls)
python -m app.verify --limit 25
python -m app.verify --run-id 1
python -m app.verify --run-id 1 --force
```
Inclusive date boundaries (`[start_date, end_date]`) use the original discovery run's saved `date_window` (computed in `RESEARCH_TIMEZONE`, defaulting to `Asia/Kolkata`), while stored timestamps remain UTC.

## Finance Contact Discovery & Lead Scoring CLIs (Phase 4)
```bash
# Preview verified companies eligible for finance contact lookup
python -m app.people --dry-run
python -m app.people --limit 15
python -m app.people --run-id 1
python -m app.people --company-id 1

# Deterministic lead scoring & ranking (no Claude API required)
python -m app.score --dry-run
python -m app.score --limit 15
```

## Personalized Outreach, Fact-Checking & Exports (Phase 5)
```bash
# Preview eligible ranked companies and channel allocation (no API calls)
python -m app.outreach --dry-run

# Generate 5 first-touch drafts (3 email, 2 LinkedIn), day-5 follow-up, and objection reply
python -m app.outreach --limit 5
python -m app.outreach --company-id 1 --channel email
python -m app.outreach --follow-up --draft-id 1
python -m app.outreach --objection --draft-id 1

# Explicit human review (never auto-approved or auto-sent)
python -m app.outreach --review --draft-id 1 --decision approve --reason "Verified manually"

# Export approved drafts (or include unapproved drafts labeled DO NOT SEND)
python -m app.outreach --export
python -m app.outreach --export --include-unapproved
```

## FastAPI & Local Dashboard (Phase 6)
```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000
```
Open in your browser:
- `http://127.0.0.1:8000/` (or `/dashboard`) — 9-view Vanilla JS workspace (Overview, Discovery & Manual JSON Import, Companies, Verification, Contacts, Outreach, Run History, Exports, Settings)
- `http://127.0.0.1:8000/docs` — Interactive OpenAPI docs for `/api/v1/*`
- `http://127.0.0.1:8000/health` — Application + SQLite health check

### Manual / Claude-Assisted JSON Import (Mode B — Without Paid API Credits)
1. Open **Discovery & Import** in the dashboard (or `GET /api/v1/research/import/template`).
2. Populate genuine researched GCC announcements with verified URLs, click **Preview & Validate Import**, then **Confirm & Commit Import**.
3. Run **Verification (Free)** (`python -m app.verify`) so every URL is fetched independently via `SourceFetcher` and SSRF/date-window checked.
4. Import researched finance contacts via `POST /api/v1/research/import-contacts` (`process_manual_contact_import`), which enforces Phase 4 independent contact verification (`review_status = 'pending'`).
5. Run **Lead Scoring (Free)** (`python -m app.score`), then author/fact-check/approve outreach drafts in the **Outreach** workspace and export CSV/Markdown files.

## Monthly Rerun Procedure
```powershell
# 1. Verify runtime window and queries (no paid calls)
python -m app.discover --dry-run

# 2. Run Mode A (API) OR Mode B (manual JSON import)
python -m app.discover --window-days 60 --max-candidates 25

# 3. Independently verify new candidates, lookup/verify contacts, and rescore
python -m app.verify --limit 25
python -m app.people --limit 15
python -m app.score --limit 25
```

## Security Boundaries & Troubleshooting
- **Security Limitation**: The FastAPI + Vanilla JS dashboard binds strictly to `127.0.0.1` for local single-user operation without multi-user authentication. Keep repositories private and never deploy unauthenticated on public networks.
- **No Auto-Send**: No email/LinkedIn delivery, scheduling, or publishing endpoints exist.
- **Database Safety**: Existing data is never wiped on startup (`init_db()` is additive/idempotent). If an upstream press site returns `403` (e.g., Cloudflare/WAF), verification routes it to `needs_review` instead of guessing or bypassing restrictions.
- **Starlette / HTTPX Test Warning**: `pytest` prints a harmless upstream `StarletteDeprecationWarning` from `fastapi.testclient` with `httpx 0.29.0`; runtime behavior is unaffected.

## Submission Deliverables (`submission/`)
- [growth-plan.md](submission/growth-plan.md) — ≤ 3-page 6-channel GTM plan & 30-day roadmap
- [researched-companies.csv](submission/researched-companies.csv) & [research-evidence.md](submission/research-evidence.md) — 17 verified India GCC leads & evidence audit
- [outreach-messages.md](submission/outreach-messages.md) — 5 first touches (3 Email, 2 LinkedIn), 1 Day-5 follow-up, 1 objection reply (fact-checked, awaiting human approval)
- [demo-script.md](submission/demo-script.md), [live-change-guide.md](submission/live-change-guide.md), & [assignment-checklist.md](submission/assignment-checklist.md)

## Running Tests
```bash
pytest -v
```
All automated tests run offline against temporary SQLite databases and mocked Anthropic/HTTPX responses using synthetic fixtures only.
