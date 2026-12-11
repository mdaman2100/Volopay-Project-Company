"""Offline tests for Phase 4 contact discovery, budgets, idempotency, and CLI."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from app.config import Settings
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.people import main as people_cli_main
from app.services.claude_client import AnthropicDiscoveryClient
from app.services.contact_discovery import run_contact_discovery
from app.services.source_fetcher import SourceFetcher


def _public_dns(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


def _seed_company_with_trigger(
    db_path: Path,
    *,
    company_name: str,
    domain: str,
    verification_status: str,
) -> tuple[int, int]:
    now = utc_now_iso()
    with connection_context(db_path) as conn:
        with transaction(conn):
            run_id = int(
                conn.execute(
                    "INSERT INTO runs (started_at, status, params_json) VALUES (?, 'completed', '{}');",
                    (now,),
                ).lastrowid
            )
            company_id = int(
                conn.execute(
                    """
                    INSERT INTO companies (name, domain, india_city, created_at, updated_at)
                    VALUES (?, ?, 'Bengaluru', ?, ?);
                    """,
                    (company_name, domain, now, now),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO triggers (
                    company_id, run_id, trigger_type, summary, event_date,
                    source_url, evidence_quote, verification_status, created_at
                ) VALUES (?, ?, 'new_gcc', 'Opened Bengaluru GCC.', '2026-11-20', ?, 'Opened Bengaluru GCC.', ?, ?);
                """,
                (
                    company_id,
                    run_id,
                    f"https://{domain}/news",
                    verification_status,
                    now,
                ),
            )
            return run_id, company_id


def _fake_claude_msg(payload: dict[str, Any], urls: list[str]) -> SimpleNamespace:
    blocks = [
        SimpleNamespace(
            type="server_tool_use",
            id="srv_1",
            name="web_search",
            input={"query": "Alpha Cloud India CFO"},
        ),
        SimpleNamespace(
            type="web_search_tool_result",
            tool_use_id="srv_1",
            content=[
                SimpleNamespace(
                    type="web_search_result",
                    url=u,
                    title="Leadership",
                    page_age="2026-11-20",
                    encrypted_content="enc",
                )
                for u in urls
            ],
        ),
        SimpleNamespace(type="text", text=json.dumps(payload), citations=[]),
    ]
    usage = SimpleNamespace(
        input_tokens=100,
        output_tokens=60,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
        server_tool_use=SimpleNamespace(web_search_requests=1, web_fetch_requests=0),
    )
    return SimpleNamespace(content=blocks, stop_reason="end_turn", usage=usage)


def test_only_verified_companies_processed_and_approved_preserved(tmp_path: Path) -> None:
    db_path = tmp_path / "people.db"
    init_db(db_path)

    _, cid_verified = _seed_company_with_trigger(
        db_path, company_name="Alpha Cloud", domain="alphacloud.com", verification_status="verified"
    )
    _, cid_pending = _seed_company_with_trigger(
        db_path, company_name="Unverified Co", domain="unverified.com", verification_status="pending"
    )

    settings = Settings(
        app_env="test",
        database_path=db_path,
        anthropic_api_key="test-key-not-real",
        anthropic_model="claude-test-model",
        max_web_searches=5,
        max_api_requests=4,
        max_retries=0,
        log_level="WARNING",
    )

    src_url = "https://alphacloud.com/leadership"
    payload = {
        "contacts": [
            {
                "full_name": "Asha Nair",
                "title": "India CFO",
                "employer": "Alpha Cloud",
                "role_scope": "India GCC",
                "profile_url": None,
                "source_url": src_url,
                "evidence_quote": "Asha Nair is India CFO at Alpha Cloud.",
                "evidence_date": "2026-11-20",
                "confidence": "high",
                "confidence_reason": "Listed on official leadership page.",
            }
        ]
    }
    ai_calls = 0

    class FakeMessages:
        def create(self, **kwargs: Any) -> Any:
            nonlocal ai_calls
            ai_calls += 1
            return _fake_claude_msg(payload, [src_url])

    ai_client = AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(messages=FakeMessages()),
        sleep_fn=lambda _: None,
    )
    fetcher = SourceFetcher(
        settings,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text="<html><body><article><p>Asha Nair is India CFO at Alpha Cloud in Bengaluru, India.</p></article></body></html>",
            )
        ),
        dns_resolver=_public_dns,
        sleep_fn=lambda _: None,
    )

    summary = run_contact_discovery(
        settings, client=ai_client, fetcher=fetcher, raw_dir=tmp_path / "raw"
    )
    assert summary.status == "completed"
    assert summary.counts.eligible_companies == 1
    assert summary.counts.high == 1
    assert ai_calls == 1

    with connection_context(db_path) as conn:
        # Unverified company must have 0 contacts
        assert (
            conn.execute(
                "SELECT COUNT(*) AS c FROM contacts WHERE company_id = ?;", (cid_pending,)
            ).fetchone()["c"]
            == 0
        )
        # Mark contact approved by human reviewer
        with transaction(conn):
            conn.execute(
                "UPDATE contacts SET review_status = 'approved' WHERE company_id = ?;",
                (cid_verified,),
            )

    # Idempotent rerun reuses recent contact without calling Claude again
    summary2 = run_contact_discovery(
        settings, client=ai_client, fetcher=fetcher, raw_dir=tmp_path / "raw"
    )
    assert ai_calls == 1
    assert summary2.counts.reused_recent == 1

    # Even with --force, approved contact is preserved (never overwritten)
    summary3 = run_contact_discovery(
        settings, force=True, client=ai_client, fetcher=fetcher, raw_dir=tmp_path / "raw"
    )
    assert summary3.outcomes[0].review_status == "approved"


def test_budget_exhaustion_preserves_partial_and_dry_run_empty_db(
    tmp_path: Path, capsys: object
) -> None:
    empty_settings = Settings(
        app_env="test",
        database_path=tmp_path / "empty.db",
        log_level="WARNING",
    )
    init_db(empty_settings.database_path)
    assert people_cli_main(["--dry-run"], settings=empty_settings) == 0
    assert "No eligible verified companies found." in capsys.readouterr().out  # type: ignore[attr-defined]

    # Seed two verified companies with max_api_requests=1 to test partial halt on budget
    db_path = tmp_path / "budget.db"
    init_db(db_path)
    _seed_company_with_trigger(
        db_path, company_name="Comp One", domain="compone.com", verification_status="verified"
    )
    _seed_company_with_trigger(
        db_path, company_name="Comp Two", domain="comptwo.com", verification_status="verified"
    )
    settings = Settings(
        app_env="test",
        database_path=db_path,
        anthropic_api_key="test-key-not-real",
        anthropic_model="claude-test-model",
        max_api_requests=1,
        max_web_searches=2,
        max_retries=0,
        log_level="WARNING",
    )

    ai_client = AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(
            messages=SimpleNamespace(
                create=lambda **_: _fake_claude_msg({"contacts": []}, [])
            )
        ),
        sleep_fn=lambda _: None,
    )
    res = run_contact_discovery(
        settings,
        client=ai_client,
        fetcher=SourceFetcher(settings, dns_resolver=_public_dns),
        raw_dir=tmp_path / "raw_budget",
    )
    assert res.status == "partial"
    assert res.counts.processed_companies == 1
    assert "budget exhausted" in (res.error_message or "").lower()
