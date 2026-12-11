"""Offline tests for Phase 4 deterministic lead scoring, boundaries, ranking, and why-now."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.config import Settings
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.score import main as score_cli_main
from app.services.lead_scoring import run_lead_scoring, score_company_lead
from app.services.why_now import generate_why_now


def _verified_notes(*, city: str = "Bengaluru", excerpt: str = "Opened GCC in Bengaluru.") -> str:
    return json.dumps(
        {
            "phase": "phase-3-verification",
            "checks": {"C_india_location": {"status": "pass", "locations": [city, "India"]}},
            "evidence_excerpt": excerpt,
        }
    )


@pytest.mark.parametrize(
    ("age_days", "expected_recency_pts"),
    [
        (0, 3),
        (14, 3),
        (15, 2),
        (30, 2),
        (31, 0),
        (60, 0),
    ],
)
def test_recency_boundaries_and_max_score_8(age_days: int, expected_recency_pts: int) -> None:
    as_of = date(2026, 12, 11)
    ev_date = (as_of - timedelta(days=age_days)).isoformat()
    res = score_company_lead(
        company_city="Bengaluru",
        trigger={
            "id": 1,
            "verification_status": "verified",
            "event_date": ev_date,
            "verify_notes": _verified_notes(
                city="Bengaluru",
                excerpt="Company launched Bengaluru GCC hiring 200 engineers with $10 million investment.",
            ),
        },
        contact={"confidence": "high", "review_status": "pending"},
        as_of_date=as_of,
        window_days=60,
    )
    assert res.eligible is True
    assert res.breakdown is not None
    assert res.breakdown.recency_points == expected_recency_pts
    assert res.total_score == expected_recency_pts + 2 + 2 + 1
    if age_days <= 14:
        assert res.total_score == 8
        assert res.priority == "High"


def test_ineligible_and_unsupported_signals_get_zero_or_excluded() -> None:
    as_of = date(2026, 12, 11)

    # Expired (> 60 days)
    expired = score_company_lead(
        company_city="Bengaluru",
        trigger={
            "id": 1,
            "verification_status": "verified",
            "event_date": (as_of - timedelta(days=61)).isoformat(),
            "verify_notes": _verified_notes(),
        },
        contact={"confidence": "high", "review_status": "approved"},
        as_of_date=as_of,
        window_days=60,
    )
    assert expired.eligible is False
    assert expired.ineligible_reason == "expired_trigger"

    # Future-dated
    future = score_company_lead(
        company_city="Bengaluru",
        trigger={
            "id": 2,
            "verification_status": "verified",
            "event_date": (as_of + timedelta(days=1)).isoformat(),
            "verify_notes": _verified_notes(),
        },
        contact=None,
        as_of_date=as_of,
        window_days=60,
    )
    assert future.eligible is False
    assert future.ineligible_reason == "future_dated_trigger"

    # Unverified trigger
    unverified = score_company_lead(
        company_city="Bengaluru",
        trigger={
            "id": 3,
            "verification_status": "needs_review",
            "event_date": as_of.isoformat(),
            "verify_notes": _verified_notes(),
        },
        contact={"confidence": "high", "review_status": "approved"},
        as_of_date=as_of,
        window_days=60,
    )
    assert unverified.eligible is False

    # Unsupported city check + unsupported scale signal -> 0 points for both
    unsupported = score_company_lead(
        company_city="Bengaluru",
        trigger={
            "id": 4,
            "verification_status": "verified",
            "event_date": as_of.isoformat(),
            "verify_notes": json.dumps(
                {
                    "checks": {"C_india_location": {"status": "needs_review"}},
                    "evidence_excerpt": "Company opened an office.",
                }
            ),
        },
        contact={"confidence": "medium", "review_status": "pending"},
        as_of_date=as_of,
        window_days=60,
    )
    assert unsupported.eligible is True
    assert unsupported.breakdown is not None
    assert unsupported.breakdown.verified_city_points == 0
    assert unsupported.breakdown.scale_signal_points == 0
    assert unsupported.breakdown.contact_confidence_points == 1
    assert unsupported.total_score == 4
    assert unsupported.priority == "Medium"


def test_why_now_separates_facts_from_hypothesis() -> None:
    res = generate_why_now(
        company_name="Alpha Cloud",
        india_city="Bengaluru",
        hq_country="United States",
        trigger_id=1,
        trigger_type="new_gcc",
        trigger_summary="Opened new Bengaluru engineering GCC with 150 engineers.",
        event_date="2026-12-01",
        trigger_source_url="https://alphacloud.com/news",
        has_size_or_investment_signal=True,
    )
    assert "may create a need for" in res.sentence
    assert "Tally" not in res.sentence
    assert "lacks" not in res.sentence
    assert "multi-entity reporting" in res.pain_categories


def test_ranking_stability_reproducibility_and_cli(tmp_path: Path, capsys: object) -> None:
    db_path = tmp_path / "score.db"
    init_db(db_path)
    settings = Settings(app_env="test", database_path=db_path, log_level="WARNING")

    # Empty DB CLI check
    assert score_cli_main(["--dry-run"], settings=settings) == 0
    assert "No eligible verified leads to rank." in capsys.readouterr().out  # type: ignore[attr-defined]

    now = utc_now_iso()
    with connection_context(db_path) as conn:
        with transaction(conn):
            run_id = int(
                conn.execute(
                    "INSERT INTO runs (started_at, status, params_json) VALUES (?, 'completed', '{}');",
                    (now,),
                ).lastrowid
            )
            # Company 1: age 20 (+2), city (+2), high (+2), no scale (+0) => 6
            c1 = int(
                conn.execute(
                    "INSERT INTO companies (name, domain, india_city, created_at, updated_at) VALUES ('Co A', 'coa.com', 'Pune', ?, ?);",
                    (now, now),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO triggers (company_id, run_id, trigger_type, summary, event_date, source_url, evidence_quote, verification_status, verify_notes, created_at)
                VALUES (?, ?, 'new_gcc', 'Opened Pune GCC.', '2026-11-21', 'https://coa.com/news', 'Opened Pune GCC.', 'verified', ?, ?);
                """,
                (c1, run_id, _verified_notes(city="Pune", excerpt="Opened Pune GCC."), now),
            )
            conn.execute(
                """
                INSERT INTO contacts (company_id, full_name, title, source_url, confidence, review_status, created_at)
                VALUES (?, 'Neha Verma', 'India CFO', 'https://coa.com/team', 'high', 'approved', ?);
                """,
                (c1, now),
            )

            # Company 2: age 5 (+3), city (+2), medium (+1), scale (+1) => 7 (ranks #1)
            c2 = int(
                conn.execute(
                    "INSERT INTO companies (name, domain, india_city, created_at, updated_at) VALUES ('Co B', 'cob.com', 'Hyderabad', ?, ?);",
                    (now, now),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO triggers (company_id, run_id, trigger_type, summary, event_date, source_url, evidence_quote, verification_status, verify_notes, created_at)
                VALUES (?, ?, 'gcc_expansion', 'Expanded Hyderabad hub with 300 engineers.', '2026-12-06', 'https://cob.com/news', 'Expanded Hyderabad hub.', 'verified', ?, ?);
                """,
                (
                    c2,
                    run_id,
                    _verified_notes(
                        city="Hyderabad",
                        excerpt="Expanded Hyderabad hub with 300 engineers.",
                    ),
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO contacts (company_id, full_name, title, source_url, confidence, review_status, created_at)
                VALUES (?, 'Rajesh Iyer', 'VP Finance India', 'https://cob.com/team', 'medium', 'pending', ?);
                """,
                (c2, now),
            )

            # Company 3: unverified trigger only -> excluded from ranking
            c3 = int(
                conn.execute(
                    "INSERT INTO companies (name, domain, india_city, created_at, updated_at) VALUES ('Co C', 'coc.com', 'Chennai', ?, ?);",
                    (now, now),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO triggers (company_id, run_id, trigger_type, summary, event_date, source_url, evidence_quote, verification_status, created_at)
                VALUES (?, ?, 'new_gcc', 'Pending Chennai GCC.', '2026-12-08', 'https://coc.com/news', 'Pending Chennai GCC.', 'pending', ?);
                """,
                (c3, run_id, now),
            )

    summary = run_lead_scoring(settings, as_of_date=date(2026, 12, 11))
    assert summary.eligible_count == 2
    assert summary.ineligible_count == 1
    assert summary.ranked_leads[0].company_domain == "cob.com"
    assert summary.ranked_leads[0].total_score == 7
    assert summary.ranked_leads[1].company_domain == "coa.com"
    assert summary.ranked_leads[1].total_score == 6

    with connection_context(db_path) as conn:
        score_rows = conn.execute(
            "SELECT company_id, total_score, priority, rule_version FROM company_scores ORDER BY total_score DESC;"
        ).fetchall()
        assert len(score_rows) == 2
        assert score_rows[0]["rule_version"] == "v1.0"

    assert score_cli_main(["--as-of-date", "2026-12-11", "--limit", "15"], settings=settings) == 0
    cli_out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "#1 Co B (cob.com) | Score: 7/8 (High)" in cli_out
