"""Offline tests for Phase 2 discovery pipeline, validation, persistence, and reruns."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.config import Settings
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.services.claude_client import AnthropicDiscoveryClient
from app.services.discovery import run_discovery


def _build_mock_client(
    responses: list[SimpleNamespace], settings: Settings
) -> AnthropicDiscoveryClient:
    iterator = iter(responses)

    class FakeMessages:
        def create(self, **kwargs: Any) -> Any:
            return next(iterator)

    return AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(messages=FakeMessages()),
        sleep_fn=lambda _: None,
    )


def _message_with_json(
    payload: dict[str, Any] | str,
    *,
    search_urls: list[str] | None = None,
    stop_reason: str = "end_turn",
    input_tokens: int = 200,
    output_tokens: int = 150,
    web_searches: int = 3,
    tool_error_code: str | None = None,
) -> SimpleNamespace:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    blocks: list[Any] = []
    if search_urls or tool_error_code:
        blocks.append(
            SimpleNamespace(
                type="server_tool_use",
                id="srv_1",
                name="web_search",
                input={"query": "GCC India 2026"},
            )
        )
    if tool_error_code:
        blocks.append(
            SimpleNamespace(
                type="web_search_tool_result",
                tool_use_id="srv_1",
                content=SimpleNamespace(
                    type="web_search_tool_result_error", error_code=tool_error_code
                ),
            )
        )
    elif search_urls:
        blocks.append(
            SimpleNamespace(
                type="web_search_tool_result",
                tool_use_id="srv_1",
                content=[
                    SimpleNamespace(
                        type="web_search_result",
                        url=url,
                        title="Official release",
                        page_age="2026-12-01",
                        encrypted_content="enc",
                    )
                    for url in search_urls
                ],
            )
        )
    citations = [
        SimpleNamespace(
            type="web_search_result_location",
            url=url,
            title="Official release",
            cited_text="GCC opened in Bengaluru.",
            encrypted_index="0",
        )
        for url in (search_urls or [])
    ]
    blocks.append(SimpleNamespace(type="text", text=text, citations=citations))
    usage = SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
        server_tool_use=SimpleNamespace(web_search_requests=web_searches, web_fetch_requests=0),
    )
    return SimpleNamespace(content=blocks, stop_reason=stop_reason, usage=usage)


def _live_test_settings(tmp_path: Path) -> Settings:
    return Settings(
        app_env="test",
        database_path=tmp_path / "discovery.db",
        anthropic_api_key="test-key-not-real",
        anthropic_model="claude-test-model",
        window_days=60,
        max_candidates=10,
        max_web_searches=6,
        max_api_requests=4,
        max_output_tokens=2048,
        max_retries=1,
        log_level="WARNING",
    )


def test_valid_discovery_partial_invalid_and_idempotent_rerun(tmp_path: Path) -> None:
    settings = _live_test_settings(tmp_path)
    raw_dir = tmp_path / "raw"
    ref_date = date(2026, 12, 11)

    payload = {
        "candidates": [
            {
                "company": "  Alpha   Cloud Inc  ",
                "domain": "www.AlphaCloud.com",
                "india_city": "Bangalore",
                "what_happened": "Launched new Bengaluru engineering GCC with 150 engineers.",
                "event_date": "2026-11-20",
                "source_url": "https://press.alphacloud.com/bengaluru-gcc?utm_source=x",
                "evidence_quote": "Alpha Cloud launches new Bengaluru capability centre.",
                "trigger_type": "new_gcc",
                "publication_date": "2026-11-21",
                "source_type": "official_press_release",
                "parent_company": "Alpha Holdings Global",
            },
            # Missing event_date -> accepted as pending with missing_event_date flag
            {
                "company": "Beta FinTech",
                "domain": "betafintech.io",
                "india_city": "Gurgaon",
                "what_happened": "Expanded Gurugram capability hub with new analytics unit.",
                "event_date": None,
                "source_url": "https://news.example.com/beta-gcc",
                "evidence_quote": "Beta FinTech expands Gurugram capability hub.",
            },
            # Second legitimate trigger for Alpha Cloud (different URL)
            {
                "company": "Alpha Cloud Inc",
                "domain": "alphacloud.com",
                "india_city": "Hyderabad",
                "what_happened": "Opened second India GCC facility in Hyderabad.",
                "event_date": "2026-12-01",
                "source_url": "https://news.example.com/alpha-hyd",
                "evidence_quote": "Alpha Cloud opens Hyderabad centre.",
            },
            # Duplicate of first trigger (same domain + normalized URL)
            {
                "company": "Alpha Cloud Inc",
                "domain": "alphacloud.com",
                "india_city": "Bengaluru",
                "what_happened": "Duplicate entry for Bengaluru GCC.",
                "event_date": "2026-11-20",
                "source_url": "https://press.alphacloud.com/bengaluru-gcc",
                "evidence_quote": "Alpha Cloud launches new Bengaluru capability centre.",
            },
            # Invalid: AI tried to inject verification_status=verified
            {
                "company": "Cheater Corp",
                "domain": "cheater.com",
                "india_city": "Pune",
                "what_happened": "Opened Pune hub.",
                "event_date": "2026-11-10",
                "source_url": "https://news.example.com/cheater",
                "evidence_quote": "Cheater opens Pune hub.",
                "verification_status": "verified",
            },
            # Invalid: news publisher domain used as company domain
            {
                "company": "Economic Times",
                "domain": "economictimes.indiatimes.com",
                "india_city": "Chennai",
                "what_happened": "Opened Chennai GCC.",
                "event_date": "2026-11-10",
                "source_url": "https://news.example.com/beta-gcc",
                "evidence_quote": "Opened Chennai GCC.",
            },
            # Invalid: out-of-window date
            {
                "company": "Old Corp",
                "domain": "oldcorp.com",
                "india_city": "Pune",
                "what_happened": "Opened Pune GCC last year.",
                "event_date": "2025-01-15",
                "source_url": "https://news.example.com/old",
                "evidence_quote": "Old Corp opened Pune GCC.",
            },
            # Invalid: ungrounded URL not in search results/citations
            {
                "company": "Hallucinated Corp",
                "domain": "hallucinated.com",
                "india_city": "Pune",
                "what_happened": "Opened Pune GCC.",
                "event_date": "2026-11-15",
                "source_url": "https://invented.example.com/fake-url",
                "evidence_quote": "Invented quote.",
            },
        ]
    }
    search_urls = [
        "https://press.alphacloud.com/bengaluru-gcc",
        "https://news.example.com/beta-gcc",
        "https://news.example.com/alpha-hyd",
        "https://news.example.com/cheater",
        "https://news.example.com/old",
    ]

    client = _build_mock_client(
        [_message_with_json(payload, search_urls=search_urls)], settings
    )
    summary = run_discovery(
        settings,
        reference_date=ref_date,
        client=client,
        raw_dir=raw_dir,
    )

    assert summary.status == "completed"
    assert summary.counts.discovered == 8
    assert summary.counts.accepted_pending == 3
    assert summary.counts.duplicate == 1
    assert summary.counts.invalid == 4
    assert summary.usage.input_tokens == 200
    assert summary.usage.output_tokens == 150
    assert summary.usage.web_search_requests == 3
    assert (raw_dir / str(summary.run_id) / "rejected_records.json").is_file()
    assert (raw_dir / str(summary.run_id) / "raw_response.json").is_file()

    # Check DB state: all pending, normalized cities, review flags preserved
    with connection_context(settings.database_path) as conn:
        rows = conn.execute(
            "SELECT verification_status, verify_notes FROM triggers ORDER BY id;"
        ).fetchall()
        assert len(rows) == 3
        assert all(r["verification_status"] == "pending" for r in rows)
        assert "ambiguous_parent_subsidiary" in rows[0]["verify_notes"]
        assert "missing_event_date" in rows[1]["verify_notes"]

        # Simulate Phase 3 verifying trigger #1, then rerun Phase 2 with same payload:
        with transaction(conn):
            conn.execute(
                "UPDATE triggers SET verification_status = 'verified', verify_notes = 'checked' WHERE id = 1;"
            )

    # Idempotent rerun must treat existing records as duplicates without overwriting verified status
    client2 = _build_mock_client(
        [_message_with_json(payload, search_urls=search_urls)], settings
    )
    summary2 = run_discovery(
        settings,
        reference_date=ref_date,
        client=client2,
        raw_dir=raw_dir,
    )
    assert summary2.counts.accepted_pending == 0
    assert summary2.counts.duplicate == 4

    with connection_context(settings.database_path) as conn:
        trig1 = conn.execute(
            "SELECT verification_status, verify_notes FROM triggers WHERE id = 1;"
        ).fetchone()
        assert trig1["verification_status"] == "verified"
        assert trig1["verify_notes"] == "checked"


def test_malformed_json_retries_once_and_recovers(tmp_path: Path) -> None:
    settings = _live_test_settings(tmp_path)
    valid_payload = {
        "candidates": [
            {
                "company": "Gamma AI",
                "domain": "gamma-ai.com",
                "india_city": "Pune",
                "what_happened": "Opened Pune engineering hub.",
                "event_date": "2026-11-25",
                "source_url": "https://news.example.com/gamma",
                "evidence_quote": "Gamma AI opens Pune engineering hub.",
            }
        ]
    }
    client = _build_mock_client(
        [
            _message_with_json("{bad json", search_urls=["https://news.example.com/gamma"]),
            _message_with_json(valid_payload, search_urls=["https://news.example.com/gamma"]),
        ],
        settings,
    )
    summary = run_discovery(
        settings,
        reference_date=date(2026, 12, 11),
        client=client,
        raw_dir=tmp_path / "raw",
    )
    assert summary.status == "completed"
    assert summary.counts.accepted_pending == 1
    assert summary.usage.retries == 1


def test_empty_results_and_missing_citations_rejected(tmp_path: Path) -> None:
    settings = _live_test_settings(tmp_path)
    client_empty = _build_mock_client([_message_with_json({"candidates": []})], settings)
    summary_empty = run_discovery(
        settings,
        reference_date=date(2026, 12, 11),
        client=client_empty,
        raw_dir=tmp_path / "raw",
    )
    assert summary_empty.status == "completed"
    assert summary_empty.counts.accepted_pending == 0

    # Candidate without web search results/citations must be rejected
    no_cit_payload = {
        "candidates": [
            {
                "company": "Uncited Corp",
                "domain": "uncited.com",
                "india_city": "Mumbai",
                "what_happened": "Launched Mumbai GCC.",
                "event_date": "2026-11-12",
                "source_url": "https://uncited.com/news",
                "evidence_quote": "Uncited launched Mumbai GCC.",
            }
        ]
    }
    client_uncited = _build_mock_client(
        [_message_with_json(no_cit_payload, search_urls=None)], settings
    )
    summary_uncited = run_discovery(
        settings,
        reference_date=date(2026, 12, 11),
        client=client_uncited,
        raw_dir=tmp_path / "raw",
    )
    assert summary_uncited.counts.accepted_pending == 0
    assert summary_uncited.counts.invalid == 1


def test_truncated_response_preserves_partial_results(tmp_path: Path) -> None:
    settings = _live_test_settings(tmp_path)
    payload = {
        "candidates": [
            {
                "company": "Delta Systems",
                "domain": "deltasys.io",
                "india_city": "Chennai",
                "what_happened": "Opened Chennai GCC hub.",
                "event_date": "2026-11-28",
                "source_url": "https://deltasys.io/press/chennai",
                "evidence_quote": "Delta Systems opens Chennai GCC.",
            }
        ]
    }
    msg = _message_with_json(
        payload,
        search_urls=["https://deltasys.io/press/chennai"],
        stop_reason="max_tokens",
    )
    client = _build_mock_client([msg], settings)
    summary = run_discovery(
        settings,
        reference_date=date(2026, 12, 11),
        client=client,
        raw_dir=tmp_path / "raw",
    )
    assert summary.status == "partial"
    assert summary.counts.accepted_pending == 1
    assert "max_output_tokens" in (summary.error_message or "")


def test_max_candidates_cap_enforced(tmp_path: Path) -> None:
    settings = _live_test_settings(tmp_path)
    urls = [f"https://news.example.com/c{i}" for i in range(4)]
    payload = {
        "candidates": [
            {
                "company": f"Comp {i}",
                "domain": f"comp{i}.com",
                "india_city": "Bengaluru",
                "what_happened": f"Comp {i} launched Bengaluru GCC.",
                "event_date": "2026-11-20",
                "source_url": urls[i],
                "evidence_quote": f"Comp {i} launched Bengaluru GCC.",
            }
            for i in range(4)
        ]
    }
    client = _build_mock_client([_message_with_json(payload, search_urls=urls)], settings)
    summary = run_discovery(
        settings,
        max_candidates=2,
        reference_date=date(2026, 12, 11),
        client=client,
        raw_dir=tmp_path / "raw",
    )
    assert summary.counts.accepted_pending == 2
    assert summary.counts.invalid == 2
