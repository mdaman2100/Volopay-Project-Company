# Volopay-Project-Company — GCC Growth Engine

Local-first growth intelligence MVP for identifying newly established or expanding Global Capability Centres (GCCs) in India, verifying trigger evidence, identifying finance decision-makers, and preparing human-reviewed outreach for Volopay.

## Project Structure

- [`gcc-growth-engine/`](gcc-growth-engine/) — Main application workspace
  - [`gcc-growth-engine/START_HERE.md`](gcc-growth-engine/START_HERE.md) — Fastest path from setup to running tests and the local dashboard
  - [`gcc-growth-engine/README.md`](gcc-growth-engine/README.md) — Full CLI, API, environment, and architecture reference
  - [`gcc-growth-engine/app/`](gcc-growth-engine/app/) — FastAPI backend, SQLite WAL persistence, discovery, verification, contact enrichment, scoring, and outreach modules
  - [`gcc-growth-engine/static/`](gcc-growth-engine/static/) — 9-view Vanilla JS local dashboard
  - [`gcc-growth-engine/submission/`](gcc-growth-engine/submission/) — GTM growth plan, researched India GCC leads & evidence audit, outreach drafts, and demo guides
  - [`gcc-growth-engine/tests/`](gcc-growth-engine/tests/) — Automated offline test suite (`pytest`)

## Key Capabilities

- **GCC Discovery (`app.discover`)**: Dynamic lookback-window query builder, bounded AI discovery, and Mode B manual JSON research import.
- **Independent Verification (`app.verify`)**: Deterministic SSRF-hardened source fetching and date-window validation without LLM guesswork.
- **Finance Contact Discovery & Scoring (`app.people`, `app.score`)**: Independent finance decision-maker verification and deterministic 0–8 lead scoring & ranking.
- **Fact-Checked Outreach & Exports (`app.outreach`)**: First-touch email/LinkedIn drafts, follow-ups, objection replies, mandatory human review (no auto-send), and formula-safe CSV/Markdown exports.
- **Local Web Workspace (`app.main`)**: FastAPI + SQLite dashboard running on `http://127.0.0.1:8000/` with interactive OpenAPI docs at `/docs`.

## Quick Start (Windows PowerShell)

```powershell
cd gcc-growth-engine
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
pytest -v
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then open:
- Dashboard UI: `http://127.0.0.1:8000/` (or `http://127.0.0.1:8000/dashboard`)
- API Docs: `http://127.0.0.1:8000/docs`
- Health Check: `http://127.0.0.1:8000/health`

For Linux/macOS instructions and full CLI usage, see [`gcc-growth-engine/START_HERE.md`](gcc-growth-engine/START_HERE.md) and [`gcc-growth-engine/README.md`](gcc-growth-engine/README.md).
