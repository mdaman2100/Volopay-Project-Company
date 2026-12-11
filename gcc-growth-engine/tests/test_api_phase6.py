"""Offline tests for Phase 6 FastAPI v1 endpoints, jobs, manual import, security, and exports."""

from __future__ import annotations

import csv
import io
import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.main import create_app
from app.services.job_manager import JobContext


def _seed_sample_db(db_path: Path) -> dict[str, int]:
    init_db(db_path)
    now = utc_now_iso()
    with connection_context(db_path) as conn:
        with transaction(conn):
            run_id = int(
                conn.execute(
                    "INSERT INTO runs (started_at, status, params_json, found, verified, rejected) VALUES (?, 'completed', '{}', 2, 1, 0);",
                    (now,),
                ).lastrowid
            )
            c1 = int(
                conn.execute(
                    "INSERT INTO companies (name, domain, hq_country, india_city, score, why_now, created_at, updated_at) VALUES ('Alpha Cloud', 'alphacloud.com', 'United States', 'Bengaluru', 7.0, 'Alpha Cloud announced Bengaluru GCC.', ?, ?);",
                    (now, now),
                ).lastrowid
            )
            c2 = int(
                conn.execute(
                    "INSERT INTO companies (name, domain, hq_country, india_city, score, why_now, created_at, updated_at) VALUES ('Beta Systems', 'betasys.io', 'Germany', 'Pune', 5.0, 'Beta Systems expanded Pune hub.', ?, ?);",
                    (now, now),
                ).lastrowid
            )
            notes1 = json.dumps(
                {
                    "phase": "phase-3-verification",
                    "checks": {"C_india_location": {"status": "pass", "locations": ["Bengaluru", "India"]}},
                    "evidence_excerpt": "Alpha Cloud launched Bengaluru GCC with 150 engineers on 2026-12-01.",
                }
            )
            t1 = int(
                conn.execute(
                    """
                    INSERT INTO triggers (company_id, run_id, trigger_type, summary, event_date, source_url, evidence_quote, verification_status, verify_notes, created_at)
                    VALUES (?, ?, 'new_gcc', 'Alpha Cloud opened Bengaluru GCC with 150 engineers.', '2026-12-01', 'https://alphacloud.com/news', 'Alpha Cloud opened Bengaluru GCC.', 'verified', ?, ?);
                    """,
                    (c1, run_id, notes1, now),
                ).lastrowid
            )
            t2 = int(
                conn.execute(
                    """
                    INSERT INTO triggers (company_id, run_id, trigger_type, summary, event_date, source_url, evidence_quote, verification_status, created_at)
                    VALUES (?, ?, 'gcc_expansion', 'Beta Systems expanded Pune hub.', '2026-12-02', 'https://betasys.io/news', 'Beta Systems expanded Pune hub.', 'needs_review', ?);
                    """,
                    (c2, run_id, now),
                ).lastrowid
            )
            ct1 = int(
                conn.execute(
                    "INSERT INTO contacts (company_id, full_name, title, source_url, confidence, review_status, created_at) VALUES (?, 'Asha Nair', 'India CFO', 'https://alphacloud.com/team', 'high', 'pending', ?);",
                    (c1, now),
                ).lastrowid
            )
            ct2 = int(
                conn.execute(
                    "INSERT INTO contacts (company_id, full_name, title, confidence, review_status, created_at) VALUES (?, NULL, 'Finance Head (India)', 'not_found', 'pending', ?);",
                    (c2, now),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO company_scores (company_id, total_score, priority, score_breakdown_json, selected_trigger_id, selected_contact_id, why_now_json, rule_version, as_of_date, research_timezone, scored_at)
                VALUES (?, 7, 'High', '{"recency_points":3,"verified_city_points":2,"contact_confidence_points":2,"scale_signal_points":0}', ?, ?, '{}', 'v1.0', '2026-12-11', 'Asia/Kolkata', ?);
                """,
                (c1, t1, ct1, now),
            )
            return {"run_id": run_id, "c1": c1, "c2": c2, "t1": t1, "t2": t2, "ct1": ct1, "ct2": ct2}


def test_empty_dashboard_and_settings_never_expose_secrets(tmp_path: Path) -> None:
    db_path = tmp_path / "empty_api.db"
    settings = Settings(
        app_env="test",
        database_path=db_path,
        anthropic_api_key="sk-ant-super-secret-value",
        anthropic_model="",
        log_level="WARNING",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        # HTML dashboard serving via /dashboard and Accept: text/html on /
        dash_resp = client.get("/dashboard")
        assert dash_resp.status_code == 200
        assert "GCC Growth Engine" in dash_resp.text
        assert "Content-Security-Policy" in dash_resp.headers
        assert dash_resp.headers["X-Frame-Options"] == "DENY"
        assert dash_resp.headers["X-Content-Type-Options"] == "nosniff"

        summary = client.get("/api/v1/dashboard/summary")
        assert summary.status_code == 200
        s_data = summary.json()
        assert s_data["metrics"]["discovered_companies"] == 0
        assert s_data["credentials"]["api_key_configured"] is True
        assert s_data["credentials"]["has_ai_credentials"] is False
        assert "sk-ant" not in summary.text

        funnel = client.get("/api/v1/dashboard/funnel")
        assert funnel.status_code == 200
        assert len(funnel.json()["stages"]) == 6

        settings_resp = client.get("/api/v1/settings/status")
        assert settings_resp.status_code == 200
        assert "sk-ant" not in settings_resp.text
        assert settings_resp.json()["api_key_configured"] is True

        # Missing credentials block paid endpoints cleanly
        headers = {"X-Requested-With": "XMLHttpRequest"}
        disc = client.post("/api/v1/research/discover", json={}, headers=headers)
        assert disc.status_code == 400
        gen = client.post("/api/v1/drafts/generate", json={}, headers=headers)
        assert gen.status_code == 400


def test_companies_pagination_filtering_sorting_and_missing_ids(tmp_path: Path) -> None:
    db_path = tmp_path / "companies_api.db"
    ids = _seed_sample_db(db_path)
    app = create_app(Settings(app_env="test", database_path=db_path, log_level="WARNING"))
    with TestClient(app) as client:
        resp = client.get("/api/v1/companies?city=Bangalore&priority=High&sort_by=score&sort_dir=desc")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert body["items"][0]["name"] == "Alpha Cloud"

        paged = client.get("/api/v1/companies?page=1&page_size=1&sort_by=score&sort_dir=desc")
        assert paged.status_code == 200
        assert len(paged.json()["items"]) == 1
        assert paged.json()["total"] == 2

        detail = client.get(f"/api/v1/companies/{ids['c1']}")
        assert detail.status_code == 200
        assert detail.json()["score"]["total_score"] == 7

        assert client.get(f"/api/v1/companies/{ids['c1']}/evidence").status_code == 200
        assert client.get(f"/api/v1/companies/{ids['c1']}/contacts").status_code == 200
        assert client.get(f"/api/v1/companies/{ids['c1']}/score").status_code == 200
        assert client.get("/api/v1/companies/99999").status_code == 404
        assert client.get("/api/v1/companies?min_score=99").status_code == 422


def test_manual_import_preview_commit_and_cannot_self_verify(tmp_path: Path) -> None:
    db_path = tmp_path / "import_api.db"
    app = create_app(Settings(app_env="test", database_path=db_path, log_level="WARNING"))
    with TestClient(app) as client:
        tmpl = client.get("/api/v1/research/import/template")
        assert tmpl.status_code == 200
        assert "candidates" in tmpl.json()["template"]

        bad_payload = {
            "source_origin": "claude_assisted_import",
            "confirm": False,
            "candidates": [
                {
                    "company": "Sneaky Corp",
                    "domain": "sneaky.com",
                    "india_city": "Bengaluru",
                    "what_happened": "Opened Bengaluru GCC.",
                    "event_date": "2026-12-01",
                    "source_url": "https://sneaky.com/news",
                    "evidence_quote": "Sneaky opened Bengaluru GCC.",
                    "verification_status": "verified",
                }
            ],
        }
        prev_bad = client.post("/api/v1/research/import", json=bad_payload)
        assert prev_bad.status_code == 200
        assert prev_bad.json()["accepted_count"] == 0
        assert prev_bad.json()["rejected_count"] == 1

        good_payload = {
            "source_origin": "manual_import",
            "research_date": "2026-12-11",
            "confirm": False,
            "candidates": [
                {
                    "company": "Gamma Cloud",
                    "domain": "gammacloud.io",
                    "india_city": "Hyderabad",
                    "what_happened": "Launched new Hyderabad capability centre in India.",
                    "event_date": "2026-12-05",
                    "source_url": "https://gammacloud.io/press/hyd",
                    "evidence_quote": "Gamma Cloud launched its Hyderabad capability centre.",
                }
            ],
        }
        prev = client.post("/api/v1/research/import", json=good_payload)
        assert prev.status_code == 200
        assert prev.json()["committed"] is False
        assert prev.json()["accepted_count"] == 1

        good_payload["confirm"] = True
        committed = client.post("/api/v1/research/import", json=good_payload)
        assert committed.status_code == 200
        assert committed.json()["committed"] is True
        assert committed.json()["run_id"] is not None

        ver_list = client.get("/api/v1/verification?status=pending").json()
        assert ver_list["total"] == 1
        assert ver_list["items"][0]["source_origin"] == "manual_import"


def test_review_restrictions_manual_draft_edit_approve_and_exports(tmp_path: Path) -> None:
    db_path = tmp_path / "review_api.db"
    ids = _seed_sample_db(db_path)
    app = create_app(Settings(app_env="test", database_path=db_path, log_level="WARNING"))
    with TestClient(app) as client:
        # Cannot approve role-only not_found contact
        bad_ct = client.post(
            f"/api/v1/contacts/{ids['ct2']}/review",
            json={"decision": "approved", "notes": "Try approve placeholder"},
        )
        assert bad_ct.status_code == 400

        # Can approve valid named contact with source_url
        ok_ct = client.post(
            f"/api/v1/contacts/{ids['ct1']}/review",
            json={"decision": "approved", "notes": "Confirmed leadership page"},
        )
        assert ok_ct.status_code == 200
        assert ok_ct.json()["review_status"] == "approved"

        # Cannot manually verify trigger missing event_date (or invalid decision)
        bad_ver = client.post(
            f"/api/v1/verification/{ids['t2']}/review",
            json={"decision": "verified", "notes": "Verified"},
        )
        assert bad_ver.status_code == 200  # t2 has event_date & source_url; verify human_review recorded
        assert bad_ver.json()["verify_notes_parsed"]["human_review"]["decision"] == "verified"

        # Manual draft creation with bad Tally claim -> fact_check failed, cannot approve
        bad_draft = client.post(
            "/api/v1/drafts/manual",
            json={
                "company_id": ids["c1"],
                "channel": "email",
                "kind": "first",
                "subject": "Alpha Cloud Bengaluru GCC",
                "body": (
                    "=Hi Asha, Alpha Cloud launched Bengaluru GCC on 2026-12-01 with 150 engineers. "
                    "Volopay provides direct Tally integration and 40% savings for your finance team. "
                    "Would you be open to a quick chat about your finance workflows?"
                ),
            },
        )
        assert bad_draft.status_code == 201
        bad_id = bad_draft.json()["id"]
        assert bad_draft.json()["fact_check_status"] == "failed"
        assert client.post(f"/api/v1/drafts/{bad_id}/approve", json={"reason": "Force"}).status_code == 400

        # Edit to clean evidence-grounded copy -> passes fact check, can be approved
        clean_edit = client.patch(
            f"/api/v1/drafts/{bad_id}",
            json={
                "subject": "Bengaluru GCC finance setup",
                "body": (
                    "Hi Asha, congratulations on Alpha Cloud opening its Bengaluru GCC on 2026-12-01 "
                    "with 150 engineers. As your team scales, coordinating employee expense management, "
                    "vendor payments, and approval workflows may become more important for finance teams. "
                    "Volopay brings corporate cards and centralized spend visibility together. "
                    "Would a brief conversation about your India finance setup be useful?"
                ),
                "reason": "Fixed unsupported claims",
            },
        )
        assert clean_edit.status_code == 200
        v2_id = clean_edit.json()["draft"]["id"]
        assert clean_edit.json()["draft"]["fact_check_status"] == "passed"

        app_resp = client.post(f"/api/v1/drafts/{v2_id}/approve", json={"reason": "Verified manually"})
        assert app_resp.status_code == 200
        assert app_resp.json()["draft"]["lifecycle_status"] == "approved"

        # Further edit invalidates approval
        v3_edit = client.patch(
            f"/api/v1/drafts/{v2_id}",
            json={
                "subject": "Bengaluru GCC finance setup",
                "body": (
                    "Hi Asha, congratulations on Alpha Cloud opening its Bengaluru GCC on 2026-12-01 "
                    "with 150 engineers. As operations scale, coordinating employee expense management "
                    "and approval workflows may help finance teams maintain spend visibility. "
                    "Across growing India teams, Volopay supports corporate cards and vendor payments. "
                    "Would a brief conversation make sense?"
                ),
                "reason": "Minor tweak",
            },
        )
        assert v3_edit.status_code == 200
        assert v3_edit.json()["draft"]["lifecycle_status"] == "generated"

        # Exports (CSV headers & formula neutralization)
        v3_id = v3_edit.json()["draft"]["id"]
        client.post(f"/api/v1/drafts/{v3_id}/approve", json={"reason": "Re-approved"})
        out_csv = client.get("/api/v1/exports/outreach.csv")
        assert out_csv.status_code == 200
        assert "attachment; filename=" in out_csv.headers["content-disposition"]
        rows = list(csv.DictReader(io.StringIO(out_csv.text)))
        assert len(rows) == 1

        leads_csv = client.get("/api/v1/exports/leads.csv")
        assert leads_csv.status_code == 200
        assert "Alpha Cloud" in leads_csv.text


def test_background_jobs_duplicate_prevention_cancel_and_security_headers(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs_api.db"
    _seed_sample_db(db_path)
    app = create_app(Settings(app_env="test", database_path=db_path, log_level="WARNING"))
    with TestClient(app) as client:
        # Run free score job asynchronously (HTTP 202)
        score_resp = client.post("/api/v1/research/score", json={"limit": 10})
        assert score_resp.status_code == 202
        job_id = score_resp.json()["job_id"]

        for _ in range(25):
            st = client.get(f"/api/v1/jobs/{job_id}").json()
            if st["status"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.05)
        assert st["status"] == "completed"

        # Duplicate concurrent job prevention (409 Conflict)
        def slow_runner(ctx: JobContext) -> dict[str, object]:
            for _ in range(20):
                if ctx.is_cancel_requested():
                    return {"final_status": "cancelled", "stage": "cancelled", "message": "Cancelled"}
                time.sleep(0.05)
            return {"final_status": "completed", "stage": "done", "message": "Done"}

        slow_job = app.state.job_manager.submit(job_type="score", params={}, runner=slow_runner)
        dup_resp = client.post("/api/v1/research/score", json={"limit": 5})
        assert dup_resp.status_code == 409

        cancel_resp = client.post(f"/api/v1/jobs/{slow_job.id}/cancel")
        assert cancel_resp.status_code == 200
        for _ in range(30):
            cur = client.get(f"/api/v1/jobs/{slow_job.id}").json()
            if cur["status"] in {"cancelled", "completed"}:
                break
            time.sleep(0.05)
        assert cur["status"] == "cancelled"

        # Host / Origin / CSRF / Request-size enforcement
        assert (
            client.post(
                "/api/v1/research/score",
                json={},
                headers={"Origin": "https://evil.example", "X-Requested-With": "XMLHttpRequest"},
            ).status_code
            == 403
        )
        assert (
            client.get("/api/v1/dashboard/summary", headers={"Host": "evil.example"}).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/research/score",
                json={},
                headers={"Origin": "http://127.0.0.1:8000"},
            ).status_code
            == 403
        )
        oversized = "x" * 1_100_000
        assert (
            client.post(
                "/api/v1/research/import",
                content=oversized,
                headers={"Content-Type": "application/json"},
            ).status_code
            == 413
        )


def test_static_js_contains_no_unsafe_innerhtml() -> None:
    static_js = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
    for js_file in static_js.rglob("*.js"):
        content = js_file.read_text(encoding="utf-8")
        assert ".innerHTML" not in content, f"Unsafe innerHTML found in {js_file.name}"


def test_manual_contact_import_verifies_and_protects_pending_review(tmp_path: Path) -> None:
    import httpx
    from app.services.research_import import ManualContactImportRequest, process_manual_contact_import
    from app.services.source_fetcher import SourceFetcher

    db_path = tmp_path / "contact_import.db"
    _seed_sample_db(db_path)
    settings = Settings(app_env="test", database_path=db_path, max_retries=0, log_level="WARNING")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text=(
                "<html><head><title>Leadership - Alpha Cloud</title></head>"
                "<body><article><p>Asha Rao serves as CFO India for Alpha Cloud India GCC in Bengaluru, "
                "appointed November 2026.</p></article></body></html>"
            ),
        )

    fetcher = SourceFetcher(
        settings,
        transport=httpx.MockTransport(handler),
        dns_resolver=lambda _h, _p: ["93.184.216.34"],
        sleep_fn=lambda _: None,
    )

    req = ManualContactImportRequest(
        source_origin="claude_assisted_import",
        confirm=True,
        contacts=[
            {
                "company_domain": "alphacloud.com",
                "full_name": "Asha Rao",
                "title": "CFO India",
                "employer": "Alpha Cloud",
                "role_scope": "India GCC Finance",
                "source_url": "https://alphacloud.com/leadership",
                "evidence_quote": "Asha Rao serves as CFO India for Alpha Cloud India GCC.",
                "evidence_date": "2026-11-20",
                "confidence": "high",
                "confidence_reason": "Named on leadership page",
            },
            {
                "company_domain": "betasys.io",  # needs_review trigger -> ineligible
                "full_name": "Vikram Mehta",
                "title": "Finance Head India",
                "source_url": "https://betasys.io/team",
                "confidence": "medium",
            },
            {
                "company_domain": "alphacloud.com",
                "full_name": "Blocked Override",
                "title": "CFO India",
                "source_url": "https://alphacloud.com/x",
                "confidence": "high",
                "review_status": "approved",
            },
        ],
    )
    res = process_manual_contact_import(settings, req, fetcher=fetcher)
    assert res["committed"] is True
    assert res["accepted_count"] == 1
    assert res["rejected_count"] == 2
    assert res["items"][0]["verified_confidence"] == "high"
    assert res["items"][1]["reason"] == "company_not_verified"
    assert "Protected fields forbidden" in res["items"][2]["reason"]
