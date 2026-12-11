"""Offline tests for Phase 4 independent finance contact verification."""

from __future__ import annotations

from datetime import date

import httpx

from app.config import Settings
from app.schemas import ContactCandidateInput, ContactConfidence
from app.services.contact_verification import (
    PLACEHOLDER_TITLE,
    verify_contact_candidate,
)
from app.services.source_fetcher import SourceFetcher


def _public_dns(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


def _fetcher_with_pages(pages: dict[str, tuple[int, str]]) -> SourceFetcher:
    def handler(request: httpx.Request) -> httpx.Response:
        entry = pages.get(str(request.url))
        if entry is None:
            return httpx.Response(404, headers={"Content-Type": "text/html"}, text="Not found")
        code, body = entry
        return httpx.Response(code, headers={"Content-Type": "text/html"}, text=body)

    settings = Settings(app_env="test", max_retries=0, request_timeout=5.0, log_level="WARNING")
    return SourceFetcher(
        settings,
        transport=httpx.MockTransport(handler),
        dns_resolver=_public_dns,
        sleep_fn=lambda _: None,
    )


def test_correct_high_confidence_india_finance_contact() -> None:
    fetcher = _fetcher_with_pages(
        {
            "https://alphacloud.com/leadership/asha-nair": (
                200,
                "<html><title>Alpha Cloud India Leadership</title><body><article>"
                "<p>Asha Nair serves as VP Finance India for Alpha Cloud Inc in Bengaluru, leading GCC finance operations.</p>"
                "</article></body></html>",
            )
        }
    )
    cand = ContactCandidateInput(
        full_name="Asha Nair",
        title="VP Finance India",
        employer="Alpha Cloud Inc",
        role_scope="India GCC Finance",
        source_url="https://alphacloud.com/leadership/asha-nair",
        evidence_quote="Asha Nair serves as VP Finance India for Alpha Cloud.",
        evidence_date=date(2026, 11, 20),
        confidence=ContactConfidence.HIGH,
    )
    res = verify_contact_candidate(
        candidate=cand,
        company_name="Alpha Cloud Inc",
        company_domain="alphacloud.com",
        parent_company=None,
        fetcher=fetcher,
    )
    assert res.accepted is True
    assert res.verified_confidence == ContactConfidence.HIGH
    assert res.needs_human_review is False


def test_medium_confidence_when_recency_date_missing() -> None:
    fetcher = _fetcher_with_pages(
        {
            "https://alphacloud.com/team": (
                200,
                "<html><title>Alpha Cloud Team</title><body><article>"
                "<p>Rohan Mehta is Finance Director India at Alpha Cloud Inc in Bengaluru.</p>"
                "</article></body></html>",
            )
        }
    )
    cand = ContactCandidateInput(
        full_name="Rohan Mehta",
        title="Finance Director India",
        employer="Alpha Cloud Inc",
        source_url="https://alphacloud.com/team",
        confidence=ContactConfidence.HIGH,  # AI overclaimed high without date
    )
    res = verify_contact_candidate(
        candidate=cand,
        company_name="Alpha Cloud Inc",
        company_domain="alphacloud.com",
        parent_company=None,
        fetcher=fetcher,
    )
    assert res.accepted is True
    assert res.verified_confidence == ContactConfidence.MEDIUM
    assert res.needs_human_review is True


def test_rejects_wrong_employer_unrelated_role_former_and_global_cfo() -> None:
    fetcher = _fetcher_with_pages(
        {
            "https://news.example/wrong-emp": (
                200,
                "<html><body><article><p>Vikram Rao is India CFO at Competitor Corp in Pune.</p></article></body></html>",
            ),
            "https://news.example/recruiter": (
                200,
                "<html><body><article><p>Priya Sen is Senior Finance Recruiter supporting Alpha Cloud India.</p></article></body></html>",
            ),
            "https://news.example/former": (
                200,
                "<html><body><article><p>Arjun Kapoor, former India CFO of Alpha Cloud Inc, stepped down in 2024.</p></article></body></html>",
            ),
            "https://news.example/global-cfo": (
                200,
                "<html><body><article><p>Jane Smith is Global CFO of Alpha Cloud Inc based in Austin, Texas.</p></article></body></html>",
            ),
        }
    )

    wrong_emp = ContactCandidateInput(
        full_name="Vikram Rao",
        title="India CFO",
        employer="Competitor Corp",
        source_url="https://news.example/wrong-emp",
        confidence=ContactConfidence.HIGH,
    )
    assert (
        verify_contact_candidate(
            candidate=wrong_emp,
            company_name="Alpha Cloud Inc",
            company_domain="alphacloud.com",
            parent_company=None,
            fetcher=fetcher,
        ).accepted
        is False
    )

    recruiter = ContactCandidateInput(
        full_name="Priya Sen",
        title="Finance Recruiter",
        employer="Alpha Cloud Inc",
        source_url="https://news.example/recruiter",
        confidence=ContactConfidence.MEDIUM,
    )
    assert (
        verify_contact_candidate(
            candidate=recruiter,
            company_name="Alpha Cloud Inc",
            company_domain="alphacloud.com",
            parent_company=None,
            fetcher=fetcher,
        ).accepted
        is False
    )

    former = ContactCandidateInput(
        full_name="Arjun Kapoor",
        title="India CFO",
        employer="Alpha Cloud Inc",
        source_url="https://news.example/former",
        confidence=ContactConfidence.HIGH,
    )
    res_former = verify_contact_candidate(
        candidate=former,
        company_name="Alpha Cloud Inc",
        company_domain="alphacloud.com",
        parent_company=None,
        fetcher=fetcher,
    )
    assert res_former.accepted is False
    assert "former_employee_or_outdated_title" in res_former.reason_codes

    global_cfo = ContactCandidateInput(
        full_name="Jane Smith",
        title="Global CFO",
        employer="Alpha Cloud Inc",
        source_url="https://news.example/global-cfo",
        confidence=ContactConfidence.HIGH,
    )
    res_global = verify_contact_candidate(
        candidate=global_cfo,
        company_name="Alpha Cloud Inc",
        company_domain="alphacloud.com",
        parent_company=None,
        fetcher=fetcher,
    )
    assert res_global.accepted is False
    assert "global_cfo_without_india_scope" in res_global.reason_codes


def test_inaccessible_profile_downgraded_and_placeholder_name_rejected() -> None:
    fetcher = _fetcher_with_pages(
        {
            "https://www.linkedin.com/in/asha-nair": (
                403,
                "<html><body>Please sign in to view this profile</body></html>",
            ),
            "https://parent.example/execs": (
                200,
                "<html><body><article><p>Kiran Joshi is VP Finance at Parent Holdings with regional oversight.</p></article></body></html>",
            ),
        }
    )

    inaccessible = ContactCandidateInput(
        full_name="Asha Nair",
        title="India CFO",
        employer="Alpha Cloud Inc",
        profile_url="https://www.linkedin.com/in/asha-nair",
        source_url="https://www.linkedin.com/in/asha-nair",
        confidence=ContactConfidence.HIGH,
    )
    res_inacc = verify_contact_candidate(
        candidate=inaccessible,
        company_name="Alpha Cloud Inc",
        company_domain="alphacloud.com",
        parent_company=None,
        fetcher=fetcher,
    )
    assert res_inacc.accepted is True
    assert res_inacc.verified_confidence == ContactConfidence.LOW
    assert res_inacc.needs_human_review is True

    placeholder = ContactCandidateInput(
        full_name="Unknown",
        title="India CFO",
        source_url="https://parent.example/execs",
        confidence=ContactConfidence.LOW,
    )
    res_place = verify_contact_candidate(
        candidate=placeholder,
        company_name="Alpha Cloud Inc",
        company_domain="alphacloud.com",
        parent_company=None,
        fetcher=fetcher,
    )
    assert res_place.accepted is False

    # Parent/subsidiary ambiguity caps confidence & requires review
    parent_ambig = ContactCandidateInput(
        full_name="Kiran Joshi",
        title="VP Finance",
        employer="Parent Holdings",
        source_url="https://parent.example/execs",
        confidence=ContactConfidence.HIGH,
    )
    res_parent = verify_contact_candidate(
        candidate=parent_ambig,
        company_name="India Sub Labs",
        company_domain="indiasub.com",
        parent_company="Parent Holdings",
        fetcher=fetcher,
    )
    assert res_parent.accepted is True
    assert res_parent.verified_confidence == ContactConfidence.LOW
    assert res_parent.needs_human_review is True

    # Role-only not_found fallback
    not_found = ContactCandidateInput(
        full_name=None,
        title=PLACEHOLDER_TITLE,
        source_url=None,
        confidence=ContactConfidence.NOT_FOUND,
    )
    res_nf = verify_contact_candidate(
        candidate=not_found,
        company_name="Alpha Cloud Inc",
        company_domain="alphacloud.com",
        parent_company=None,
        fetcher=fetcher,
    )
    assert res_nf.accepted is True
    assert res_nf.full_name is None
    assert res_nf.title == PLACEHOLDER_TITLE
    assert res_nf.verified_confidence == ContactConfidence.NOT_FOUND


def test_buyer_title_comma_and_chief_finance_and_operating_officer() -> None:
    fetcher = _fetcher_with_pages(
        {
            "https://corp.example/axa-execs": (
                200,
                "<html><body><article><p>Maha Benchiba is Chief Finance and Operating Officer at Beta Assurance GBS in Bengaluru.</p></article></body></html>",
            ),
            "https://corp.example/gl-execs": (
                200,
                "<html><body><article><p>Rajat Mehta serves as VP, Finance for Gamma Logic India in Bengaluru.</p></article></body></html>",
            ),
        }
    )
    res_cfo_coo = verify_contact_candidate(
        candidate=ContactCandidateInput(
            full_name="Maha Benchiba",
            title="Chief Finance and Operating Officer",
            employer="Beta Assurance GBS",
            role_scope="India Finance",
            source_url="https://corp.example/axa-execs",
            evidence_date=date(2026, 12, 1),
            confidence=ContactConfidence.HIGH,
        ),
        company_name="Beta Assurance",
        company_domain="betaassurance.com",
        parent_company=None,
        fetcher=fetcher,
    )
    assert res_cfo_coo.accepted is True
    assert res_cfo_coo.verified_confidence == ContactConfidence.HIGH

    res_vp_comma = verify_contact_candidate(
        candidate=ContactCandidateInput(
            full_name="Rajat Mehta",
            title="VP, Finance",
            employer="Gamma Logic India",
            role_scope="India Finance",
            source_url="https://corp.example/gl-execs",
            evidence_date=date(2026, 12, 1),
            confidence=ContactConfidence.HIGH,
        ),
        company_name="Gamma Logic",
        company_domain="gammalogic.com",
        parent_company=None,
        fetcher=fetcher,
    )
    assert res_vp_comma.accepted is True
    assert res_vp_comma.verified_confidence == ContactConfidence.HIGH
