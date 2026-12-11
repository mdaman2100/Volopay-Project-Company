# START HERE

Fastest path from zero to a verified local server and passing tests.

## Windows (PowerShell)
```powershell
cd gcc-growth-engine
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
pytest -v
python -m app.discover --dry-run
python -m app.verify --dry-run
python -m app.people --dry-run
python -m app.score --dry-run
python -m app.outreach --dry-run
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Linux / macOS
```bash
cd gcc-growth-engine
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
pytest -v
python -m app.discover --dry-run
python -m app.verify --dry-run
python -m app.people --dry-run
python -m app.score --dry-run
python -m app.outreach --dry-run
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then open or curl:
- Dashboard UI: `http://127.0.0.1:8000/` or `http://127.0.0.1:8000/dashboard`
- API docs: `http://127.0.0.1:8000/docs`
- Health check: `http://127.0.0.1:8000/health`
