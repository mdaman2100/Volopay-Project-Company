"""Offline tests for Phase 5 outreach generation, lifecycle, exports, and CLI."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.config import Settings
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.outreach import main as outreach_cli_main
from app.services.claude_client import AnthropicDiscoveryClient
from app.services.draft_manager import approve_draft, edit_draft, recheck_draft, reject_draft
from app.services.exporter import export_outreach_drafts, sanitize_csv_cell
from app.services.outreach_generator import (
    generate_first_touch_outreach,
    generate_followup_draft,
    generate_objection_draft,
)


def _seed_qualified_company(
    db_path: Path,
    *,
    idx: int,
    city: str = "Bengaluru",
    verification_status: str = "verified",
    event_date: str = "2026-12-01",
    score: float = 8.0,
    contact_name: str | None = None,
    contact_conf: str = "high",
) -> int:
    now = utc_now_iso()
    name = f"Company{idx} Tech"
    domain = f"company{idx}.com"
    with connection_context(db_path) as conn:
        with transaction(conn):
            run_id = int(
                conn.execute(
                    "INSERT INTO runs (started_at, status, params_json) VALUES (?, 'completed', '{}');",
                    (now,),
                ).lastrowid
            )
            cid = int(
                conn.execute(
                    """
                    INSERT INTO companies (name, domain, hq_country, india_city, score, why_now, created_at, updated_at)
                    VALUES (?, ?, 'United States', ?, ?, ?, ?, ?);
                    """,
                    (
                        name,
                        domain,
                        city,
                        score,
                        f"The announced {name} GCC in {city} may create a need for spend visibility.",
                        now,
                        now,
                    ),
                ).lastrowid
            )
            verify_notes = json.dumps(
                {
                    "phase": "phase-3-verification",
                    "checks": {"C_india_location": {"status": "pass", "locations": [city, "India"]}},
                    "evidence_excerpt": f"{name} launched a new {city} GCC on {event_date}.",
                }
            )
            tid = int(
                conn.execute(
                    """
                    INSERT INTO triggers (
                        company_id, run_id, trigger_type, summary, event_date,
                        source_url, evidence_quote, verification_status, verify_notes, created_at
                    ) VALUES (?, ?, 'new_gcc', ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        cid,
                        run_id,
                        f"{name} opened {city} GCC.",
                        event_date,
                        f"https://{domain}/gcc-news",
                        f"{name} opened {city} GCC.",
                        verification_status,
                        verify_notes,
                        now,
                    ),
                ).lastrowid
            )
            if contact_name is not None:
                conn.execute(
                    """
                    INSERT INTO contacts (company_id, full_name, title, source_url, confidence, review_status, created_at)
                    VALUES (?, ?, 'India CFO', ?, ?, 'approved', ?);
                    """,
                    (cid, contact_name, f"https://{domain}/team", contact_conf, now),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO contacts (company_id, full_name, title, confidence, review_status, created_at)
                    VALUES (?, NULL, 'Finance Head (India)', 'not_found', 'pending', ?);
                    """,
                    (cid, now),
                )
            return cid


def _outreach_settings(tmp_path: Path, db_path: Path, max_api_requests: int = 12) -> Settings:
    return Settings(
        app_env="test",
        database_path=db_path,
        anthropic_api_key="test-key-not-real",
        anthropic_model="claude-test-model",
        max_api_requests=max_api_requests,
        max_retries=0,
        log_level="WARNING",
    )


def _mock_ai_client(settings: Settings, generator_fn: Any) -> AnthropicDiscoveryClient:
    class FakeMessages:
        def create(self, **kwargs: Any) -> Any:
            user_text = kwargs["messages"][0]["content"]
            payload = generator_fn(user_text)
            text = payload if isinstance(payload, str) else json.dumps(payload)
            usage = SimpleNamespace(
                input_tokens=110,
                output_tokens=70,
                cache_creation_input_tokens=0,
                cache_read_input_tokens=0,
                server_tool_use=None,
            )
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text=text, citations=[])],
                stop_reason="end_turn",
                usage=usage,
            )

    return AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(messages=FakeMessages()),
        sleep_fn=lambda _: None,
    )


def _build_clean_payload_from_prompt(user_prompt: str) -> dict[str, Any]:
    # Extract IDs/channel/company dynamically from rendered prompt for deterministic mock
    import re

    cid = int(re.search(r"Target Company ID:\s*`?(\d+)`?", user_prompt).group(1))
    tid = int(re.search(r"Trigger ID:\s*`?(\d+)`?", user_prompt).group(1))
    ch = re.search(r"Channel:\s*`?(email|linkedin)`?", user_prompt).group(1)
    dt = re.search(r"Draft Type:\s*`?(first|followup|objection)`?", user_prompt).group(1)
    parent_m = re.search(r"Parent Draft ID:\s*`?(\d+|null)`?", user_prompt).group(1)
    parent_id = None if parent_m == "null" else int(parent_m)
    contact_m = re.search(r"Contact ID:\s*`?(\d+|null)`?", user_prompt).group(1)
    contact_id = None if contact_m == "null" else int(contact_m)
    comp_name = f"Company{cid} Tech"
    sal = re.search(r"Salutation target:\s*`?([^)`\n]+)`?\)", user_prompt).group(1).strip()
    greeting = f"Hi {sal.split()[0]}" if sal != "Finance Team" else "Hi Finance Team"

    if dt == "followup":
        body = (
            f"{greeting}, sharing a quick additional angle for {comp_name}'s Bengaluru GCC setup. "
            "Many growing finance teams add structured approval workflows and corporate card controls "
            "as local vendor and employee spend grows. Would a short conversation about your workflow priorities be useful?"
        )
        return {
            "company_id": cid,
            "contact_id": contact_id,
            "trigger_id": tid,
            "channel": ch,
            "draft_type": dt,
            "linkedin_subtype": None if ch == "email" else "direct_message",
            "subject": f"Approvals for {comp_name}" if ch == "email" else None,
            "body": body,
            "factual_claims": [f"{comp_name} opened Bengaluru GCC"],
            "evidence_ids": ["E1", "E2", "P1", "P4"],
            "cta": "Would a short conversation be useful?",
            "personalization_reason": "Bengaluru GCC launch follow-up.",
            "parent_draft_id": parent_id,
        }
    if dt == "objection":
        body = (
            f"{greeting}, that makes complete sense — if bank cards and Tally work well for {comp_name}, "
            "there is no need to disrupt them. Volopay's relevance is in pre-accounting employee expenses, "
            "card limits, and approval workflows before entries reach your ledger. Worth a quick look?"
        )
        return {
            "company_id": cid,
            "contact_id": contact_id,
            "trigger_id": tid,
            "channel": ch,
            "draft_type": dt,
            "linkedin_subtype": None if ch == "email" else "direct_message",
            "subject": f"Re: {comp_name} spend" if ch == "email" else None,
            "body": body,
            "factual_claims": ["Complementary pre-accounting workflow"],
            "evidence_ids": ["E1", "P1", "P2", "P4"],
            "cta": "Worth a quick look?",
            "personalization_reason": "Tally/bank-cards objection reply.",
            "parent_draft_id": parent_id,
        }
    if ch == "linkedin":
        body = (
            f"{greeting}, congrats on {comp_name} launching its Bengaluru GCC. "
            "As operations scale, coordinating employee expenses and vendor approvals may grow more complex. "
            "Open to connecting on how India GCC finance teams manage spend visibility?"
        )
        return {
            "company_id": cid,
            "contact_id": contact_id,
            "trigger_id": tid,
            "channel": "linkedin",
            "draft_type": "first",
            "linkedin_subtype": "connection_request",
            "subject": None,
            "body": body,
            "factual_claims": [f"{comp_name} launched Bengaluru GCC"],
            "evidence_ids": ["E1", "E2", "P2", "P6"],
            "cta": "Open to connecting?",
            "personalization_reason": "LinkedIn note tied to Bengaluru GCC.",
            "parent_draft_id": None,
        }
    body = (
        f"{greeting}, congratulations on {comp_name} opening its new Bengaluru GCC on 2026-12-01. "
        "As the India operation expands, coordinating employee expense management, vendor payments, "
        "and multi-level approval workflows may become more important for finance teams. "
        "Volopay brings corporate cards and spend visibility into one workflow. "
        "Would a brief conversation about your India finance setup be useful?"
    )
    return {
        "company_id": cid,
        "contact_id": contact_id,
        "trigger_id": tid,
        "channel": "email",
        "draft_type": "first",
        "linkedin_subtype": None,
        "subject": f"{comp_name} Bengaluru GCC finance",
        "body": body,
        "factual_claims": [f"{comp_name} opened Bengaluru GCC on 2026-12-01"],
        "evidence_ids": ["E1", "E2", "P1", "P2", "P4"],
        "cta": "Would a brief conversation be useful?",
        "personalization_reason": "Email tied to Bengaluru GCC launch.",
        "parent_draft_id": None,
    }


def test_five_companies_two_channels_followup_objection_and_lifecycle(tmp_path: Path) -> None:
    db_path = tmp_path / "outreach.db"
    init_db(db_path)
    settings = _outreach_settings(tmp_path, db_path)

    # Seed 5 qualified companies + 1 unverified + 1 expired (must be excluded)
    for idx in range(1, 6):
        _seed_qualified_company(
            db_path,
            idx=idx,
            score=9 - idx,
            contact_name=f"Leader{idx} Rao" if idx <= 3 else None,
        )
    _seed_qualified_company(db_path, idx=6, verification_status="pending", score=8.0)
    _seed_qualified_company(db_path, idx=7, event_date="2025-01-01", score=8.0)

    client = _mock_ai_client(settings, _build_clean_payload_from_prompt)
    summary = generate_first_touch_outreach(
        settings,
        limit=5,
        as_of_date=date(2026, 12, 11),
        client=client,
        raw_dir=tmp_path / "raw_out",
    )
    assert summary.status == "completed"
    assert summary.counts.eligible_companies == 5
    assert summary.counts.shortfall == 0
    assert summary.counts.generated == 5
    assert summary.counts.passed == 5

    channels = [d.channel for d in summary.drafts]
    assert channels.count("email") == 3
    assert channels.count("linkedin") == 2

    # Idempotent rerun reuses existing drafts without extra AI calls
    calls_before = summary.usage.api_requests
    summary_rerun = generate_first_touch_outreach(
        settings,
        limit=5,
        as_of_date=date(2026, 12, 11),
        client=client,
        raw_dir=tmp_path / "raw_out",
    )
    assert summary_rerun.counts.reused_existing == 5
    assert summary_rerun.usage.api_requests == 0
    assert calls_before == 5

    # Day-5 follow-up and objection reply linked to first email draft
    first_email_id = next(d.draft_id for d in summary.drafts if d.channel == "email")
    assert first_email_id is not None

    fu_res = generate_followup_draft(
        settings, parent_draft_id=first_email_id, client=client, raw_dir=tmp_path / "raw_out"
    )
    assert fu_res.status == "completed"
    assert fu_res.drafts[0].draft_type == "followup"

    obj_res = generate_objection_draft(
        settings, parent_draft_id=first_email_id, client=client, raw_dir=tmp_path / "raw_out"
    )
    assert obj_res.status == "completed"
    assert obj_res.drafts[0].draft_type == "objection"

    with connection_context(db_path) as conn:
        fu_meta = conn.execute(
            "SELECT parent_draft_id, relative_timing_days FROM draft_metadata WHERE draft_id = ?;",
            (fu_res.drafts[0].draft_id,),
        ).fetchone()
        assert fu_meta["parent_draft_id"] == first_email_id
        assert fu_meta["relative_timing_days"] == 5

    # Human approval, manual edit invalidating approval, and version preservation
    approve_draft(settings, draft_id=first_email_id, reason="Reviewed by growth lead")
    edited = edit_draft(
        settings,
        draft_id=first_email_id,
        body=(
            "Hi Leader1, congratulations on Company1 Tech opening its new Bengaluru GCC on 2026-12-01. "
            "As your India operation grows, coordinating employee expense management, vendor payments, "
            "and multi-level approval workflows may help finance stay ahead of spend. Volopay supports "
            "corporate cards and centralized spend visibility for finance teams. Would a brief chat be useful?"
        ),
        reason="Tightened wording",
    )
    new_draft_id = edited["draft_id"]
    assert new_draft_id != first_email_id

    with connection_context(db_path) as conn:
        old_meta = conn.execute(
            "SELECT is_latest, lifecycle_status FROM draft_metadata WHERE draft_id = ?;",
            (first_email_id,),
        ).fetchone()
        new_row = conn.execute(
            "SELECT d.status, dm.is_latest, dm.version, dm.lifecycle_status FROM drafts d JOIN draft_metadata dm ON dm.draft_id = d.id WHERE d.id = ?;",
            (new_draft_id,),
        ).fetchone()
        assert old_meta["is_latest"] == 0
        assert new_row["is_latest"] == 1
        assert new_row["version"] == 2
        assert new_row["status"] == "draft"
        assert new_row["lifecycle_status"] == "generated"

    # Re-approve edited draft + export approved vs unapproved
    approve_draft(settings, draft_id=new_draft_id, reason="Approved v2")
    exp_approved = export_outreach_drafts(settings, export_dir=tmp_path / "exports")
    assert exp_approved.row_count == 1
    assert exp_approved.csv_path.is_file()
    assert exp_approved.markdown_path.is_file()

    exp_review = export_outreach_drafts(
        settings, export_dir=tmp_path / "exports", include_unapproved=True
    )
    assert exp_review.row_count == 7  # 5 first-touch latest + 1 followup + 1 objection


def test_regeneration_once_blocks_failed_approval_and_handles_shortfall(tmp_path: Path) -> None:
    db_path = tmp_path / "regen.db"
    init_db(db_path)
    settings = _outreach_settings(tmp_path, db_path, max_api_requests=4)

    # Fewer than 5 qualified companies (only 1)
    _seed_qualified_company(db_path, idx=1, contact_name="Neha Shah")

    calls = 0

    def always_bad_payload(prompt: str) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        p = _build_clean_payload_from_prompt(prompt)
        p["body"] = (
            "Hi Neha, Company1 Tech gets direct Tally integration and 40% savings in Pune! Worth a chat?"
        )
        return p

    client = _mock_ai_client(settings, always_bad_payload)
    summary = generate_first_touch_outreach(
        settings,
        limit=5,
        as_of_date=date(2026, 12, 11),
        client=client,
        raw_dir=tmp_path / "raw_regen",
    )
    assert summary.counts.eligible_companies == 1
    assert summary.counts.shortfall == 4
    assert summary.counts.regenerated == 1
    assert calls == 2  # initial + 1 bounded regeneration only
    assert summary.counts.failed == 1

    failed_draft_id = summary.drafts[0].draft_id
    assert failed_draft_id is not None
    with pytest.raises(ValueError, match="failed mandatory fact checks"):
        approve_draft(settings, draft_id=failed_draft_id, reason="Force approve")

    rej = reject_draft(settings, draft_id=failed_draft_id, reason="Failed Tally/city checks")
    assert rej["lifecycle_status"] == "rejected"


def test_recheck_invalidates_approval_when_underlying_evidence_changes(tmp_path: Path) -> None:
    db_path = tmp_path / "drift.db"
    init_db(db_path)
    settings = _outreach_settings(tmp_path, db_path)
    cid = _seed_qualified_company(db_path, idx=1, contact_name="Asha Nair")

    client = _mock_ai_client(settings, _build_clean_payload_from_prompt)
    res = generate_first_touch_outreach(
        settings, company_id=cid, as_of_date=date(2026, 12, 11), client=client, raw_dir=tmp_path / "raw"
    )
    did = res.drafts[0].draft_id
    assert did is not None
    approve_draft(settings, draft_id=did, reason="Approved before drift")

    # Mutate underlying contact name -> evidence hash changes
    with connection_context(db_path) as conn:
        with transaction(conn):
            conn.execute("UPDATE contacts SET full_name = 'Different Name' WHERE company_id = ?;", (cid,))

    rechecked = recheck_draft(settings, draft_id=did)
    assert rechecked["evidence_changed"] is True
    assert rechecked["lifecycle_status"] == "needs_review"


def test_csv_formula_injection_protection_and_empty_dry_run(
    tmp_path: Path, capsys: object
) -> None:
    assert sanitize_csv_cell("=CMD('calc')") == "'=CMD('calc')"
    assert sanitize_csv_cell("+1234") == "'+1234"
    assert sanitize_csv_cell("-2+3") == "'-2+3"
    assert sanitize_csv_cell("@SUM(A1:A2)") == "'@SUM(A1:A2)"
    assert sanitize_csv_cell("  =HYPERLINK()") == "'  =HYPERLINK()"
    assert sanitize_csv_cell("Safe text") == "Safe text"

    db_path = tmp_path / "csv.db"
    init_db(db_path)
    settings = _outreach_settings(tmp_path, db_path)
    cid = _seed_qualified_company(db_path, idx=1, contact_name="Asha Nair")

    # Empty export / dry-run CLI check
    assert outreach_cli_main(["--dry-run"], settings=settings) == 0
    assert "DRY-RUN" in capsys.readouterr().out  # type: ignore[attr-defined]

    # Store draft with risky '=' prefix in body (via manual edit) and verify CSV neutralization
    client = _mock_ai_client(settings, _build_clean_payload_from_prompt)
    res = generate_first_touch_outreach(
        settings, company_id=cid, as_of_date=date(2026, 12, 11), client=client, raw_dir=tmp_path / "raw"
    )
    did = res.drafts[0].draft_id
    assert did is not None
    edited = edit_draft(
        settings,
        draft_id=did,
        body=(
            "=Hi Asha, congratulations on Company1 Tech opening its Bengaluru GCC on 2026-12-01. "
            "As operations grow, managing employee expenses and approvals may require stronger controls. "
            "Volopay helps connect corporate cards and spend visibility. Worth a brief chat?"
        ),
    )
    exp = export_outreach_drafts(settings, export_dir=tmp_path / "exports", include_unapproved=True)
    with exp.csv_path.open("r", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["body"].startswith("'=")
    assert "UNAPPROVED" in rows[0]["approval_status"]
    assert edited["draft_id"] != did


def test_empty_database_cli_dry_run_and_no_sending_capability(
    tmp_path: Path, capsys: object
) -> None:
    empty_settings = Settings(
        app_env="test",
        database_path=tmp_path / "empty_outreach.db",
        log_level="WARNING",
    )
    assert outreach_cli_main(["--dry-run"], settings=empty_settings) == 0
    assert "No eligible qualified leads found for outreach." in capsys.readouterr().out  # type: ignore[attr-defined]
