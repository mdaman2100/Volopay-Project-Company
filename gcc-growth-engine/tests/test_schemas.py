"""Tests for strict Pydantic v2 data contracts."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

from app.schemas import (
    Channel,
    CompanyRecord,
    ContactConfidence,
    DiscoveryCandidate,
    DraftKind,
    OutreachDraft,
    RunConfig,
    RunResult,
    RunStatus,
    VerificationStatus,
    VerifiedTrigger,
    FinanceContact,
)


def _valid_candidate_payload() -> dict[str, object]:
    return {
        "company": "Example Tech Inc",
        "domain": "www.ExampleTech.com",
        "india_city": "Bangalore",
        "what_happened": "Opened new engineering GCC in Bengaluru for product R&D.",
        "event_date": "2026-11-15",
        "source_url": "https://news.example.com/gcc-launch",
        "evidence_quote": "Example Tech opens new Bengaluru centre.",
    }


def test_discovery_candidate_normalizes_and_rejects_extra_fields() -> None:
    candidate = DiscoveryCandidate(**_valid_candidate_payload())
    assert candidate.domain == "exampletech.com"
    assert candidate.india_city == "Bengaluru"
    assert candidate.event_date == date(2026, 11, 15)

    # AI output cannot inject verification_status or unexpected fields
    payload_with_extra = _valid_candidate_payload()
    payload_with_extra["verification_status"] = "verified"
    with pytest.raises(ValidationError):
        DiscoveryCandidate(**payload_with_extra)


def test_verified_trigger_separates_ai_from_independent_verification() -> None:
    candidate = DiscoveryCandidate(**_valid_candidate_payload())
    pending = VerifiedTrigger.from_candidate(candidate, company_id=1, run_id=1)
    assert pending.verification_status == VerificationStatus.PENDING

    with pytest.raises(ValidationError):
        VerifiedTrigger(
            trigger_type="gcc_announcement",
            summary="Opened Bengaluru GCC",
            source_url="https://news.example.com/gcc-launch",
            evidence_quote="Opened Bengaluru GCC.",
            verification_status=VerificationStatus.VERIFIED,
        )

    verified = VerifiedTrigger(
        trigger_type="gcc_announcement",
        summary="Opened Bengaluru GCC",
        source_url="https://news.example.com/gcc-launch",
        evidence_quote="Opened Bengaluru GCC.",
        verification_status=VerificationStatus.VERIFIED,
        verify_notes="Confirmed quote and date directly on source page.",
        checked_at=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
    )
    assert verified.verification_status == VerificationStatus.VERIFIED


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://example.com/file",
        "javascript:alert(1)",
        "/relative/path",
        "https://example.com/has space",
        "not-a-url",
    ],
)
def test_invalid_urls_rejected(bad_url: str) -> None:
    payload = _valid_candidate_payload()
    payload["source_url"] = bad_url
    with pytest.raises(ValidationError):
        DiscoveryCandidate(**payload)


@pytest.mark.parametrize(
    "bad_date",
    [
        "Nov 2026",
        "2026/11/15",
        "2026-02-30",
        "15-11-2026",
        1700000000,
    ],
)
def test_invalid_dates_rejected_without_coercion(bad_date: object) -> None:
    payload = _valid_candidate_payload()
    payload["event_date"] = bad_date
    with pytest.raises(ValidationError):
        DiscoveryCandidate(**payload)


def test_word_limits_enforced_for_summary_and_quote() -> None:
    too_long_summary = " ".join(["word"] * 26)
    payload = _valid_candidate_payload()
    payload["what_happened"] = too_long_summary
    with pytest.raises(ValidationError, match="25 words"):
        DiscoveryCandidate(**payload)

    too_long_quote = " ".join(["quote"] * 16)
    payload2 = _valid_candidate_payload()
    payload2["evidence_quote"] = too_long_quote
    with pytest.raises(ValidationError, match="15 words"):
        DiscoveryCandidate(**payload2)


def test_finance_contact_evidence_and_not_found_rules() -> None:
    # Valid named contact with evidence URL
    valid = FinanceContact(
        full_name="Asha Nair",
        title="VP Finance India",
        source_url="https://company.example/leadership",
        confidence=ContactConfidence.HIGH,
    )
    assert valid.full_name == "Asha Nair"

    # Valid not_found contact
    missing = FinanceContact(
        full_name=None,
        title="India CFO",
        confidence=ContactConfidence.NOT_FOUND,
    )
    assert missing.full_name is None

    # Named contact missing source_url -> rejected
    with pytest.raises(ValidationError, match="source_url"):
        FinanceContact(
            full_name="Asha Nair",
            title="VP Finance India",
            source_url=None,
            confidence=ContactConfidence.HIGH,
        )

    # not_found contact with invented name -> rejected
    with pytest.raises(ValidationError, match="not_found"):
        FinanceContact(
            full_name="Invented CFO",
            title="India CFO",
            source_url="https://company.example/about",
            confidence=ContactConfidence.NOT_FOUND,
        )


def test_run_config_and_scores_reject_invalid_limits_and_coercion() -> None:
    with pytest.raises(ValidationError):
        RunConfig(window_days=0)
    with pytest.raises(ValidationError):
        RunConfig(max_companies=-5)
    with pytest.raises(ValidationError):
        RunConfig(window_days="60")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        RunConfig(window_days=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        RunConfig(target_cities=[])

    with pytest.raises(ValidationError):
        CompanyRecord(name="Test", domain="test.example", score=-1.0)
    with pytest.raises(ValidationError):
        CompanyRecord(name="Test", domain="test.example", score=True)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        RunResult(
            started_at=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
            status=RunStatus.FAILED,
            found=-1,
        )


def test_outreach_draft_channel_validation() -> None:
    draft = OutreachDraft(
        channel=Channel.EMAIL,
        kind=DraftKind.FIRST,
        subject="Bengaluru GCC finance setup",
        body="Draft body grounded in verified announcement.",
    )
    assert draft.channel == Channel.EMAIL

    with pytest.raises(ValidationError):
        OutreachDraft(
            channel=Channel.LINKEDIN,
            kind=DraftKind.FIRST,
            subject="Should not exist on LinkedIn",
            body="LinkedIn note.",
        )

    with pytest.raises(ValidationError):
        OutreachDraft(
            channel=Channel.EMAIL,
            kind=DraftKind.FIRST,
            subject=None,
            body="Missing subject.",
        )
