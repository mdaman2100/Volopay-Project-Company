"""Independent Phase 4 verification for finance decision-maker contacts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.config import CITY_ALIASES
from app.schemas import ContactCandidateInput, ContactConfidence, ReviewStatus
from app.services.evidence_extractor import (
    ExtractedEvidence,
    check_company_in_evidence,
    extract_evidence,
    normalize_company_aliases,
)
from app.services.source_fetcher import FetchResult, SourceFetcher

PLACEHOLDER_TITLE = "Finance Head (India)"

_BUYER_FINANCE_TITLE_RE = re.compile(
    r"\b(?:"
    r"(?:india|country|regional|gcc)\s+cfo|"
    r"cfo\b|"
    r"chief\s+financ(?:ial|e)(?:\s+and\s+\w+)?\s+officer|"
    r"finance\s+head|"
    r"head\s+of\s+(?:corporate\s+)?finance|"
    r"(?:corporate\s+)?finance\s+director|"
    r"director\s+(?:of\s+)?(?:corporate\s+)?finance|"
    r"(?:country\s+|financial\s+)?controller|"
    r"vp,?\s+(?:of\s+)?(?:corporate\s+)?finance|"
    r"vice\s+president,?\s+(?:of\s+)?(?:corporate\s+)?finance|"
    r"(?:gcc\s+)?finance\s+lead|"
    r"head\s+of\s+financial\s+operations"
    r")\b",
    re.IGNORECASE,
)

_NON_BUYER_ROLE_RE = re.compile(
    r"\b(?:"
    r"recruit(?:er|ing|ment)|talent\s+acquisition|hr\b|human\s+resources|"
    r"consultant|advisor|audit\s+partner|external\s+auditor|"
    r"sales|marketing|software\s+engineer|product\s+manager|"
    r"business\s+development|account\s+executive"
    r")\b",
    re.IGNORECASE,
)

_GLOBAL_ONLY_CFO_RE = re.compile(
    r"\b(?:global\s+cfo|group\s+cfo|worldwide\s+cfo|global\s+chief\s+financial\s+officer)\b",
    re.IGNORECASE,
)

_FORMER_ROLE_RE = re.compile(
    r"\b(?:former|ex-|previously|stepped\s+down|departed|retired|left\s+the\s+company|"
    r"until\s+20[0-2]\d|succeeded\s+by|prior\s+to\s+joining|erstwhile)\b",
    re.IGNORECASE,
)

_INDIA_SCOPE_RE = re.compile(
    r"\b(?:"
    + "|".join(re.escape(k) for k in sorted(set(CITY_ALIASES.keys()) | {"india", "indian", "gcc", "global capability", "south asia"}))
    + r")\b",
    re.IGNORECASE,
)

_PII_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


@dataclass
class VerifiedContactResult:
    """Result of independently verifying an AI-proposed contact candidate."""

    full_name: str | None
    title: str
    employer: str | None
    role_scope: str | None
    profile_url: str | None
    source_url: str | None
    ai_confidence: ContactConfidence
    verified_confidence: ContactConfidence
    review_status: ReviewStatus
    accepted: bool
    reason_codes: list[str] = field(default_factory=list)
    confidence_reason: str = ""
    evidence_quote: str = ""
    evidence_date: str | None = None
    needs_human_review: bool = False


def make_not_found_contact(reason: str = "no_reliable_contact_identified") -> VerifiedContactResult:
    """Create a strictly compliant role-only not_found placeholder."""
    return VerifiedContactResult(
        full_name=None,
        title=PLACEHOLDER_TITLE,
        employer=None,
        role_scope="India GCC Finance",
        profile_url=None,
        source_url=None,
        ai_confidence=ContactConfidence.NOT_FOUND,
        verified_confidence=ContactConfidence.NOT_FOUND,
        review_status=ReviewStatus.PENDING,
        accepted=True,
        reason_codes=[reason],
        confidence_reason="No reliable named finance decision-maker identified from public sources.",
        evidence_quote="",
        evidence_date=None,
        needs_human_review=False,
    )


def sanitize_no_pii_text(text: str) -> str:
    """Redact personal email addresses from text before storage."""
    return _PII_EMAIL_RE.sub("[redacted-email]", text).strip()


def verify_contact_candidate(
    *,
    candidate: ContactCandidateInput,
    company_name: str,
    company_domain: str,
    parent_company: str | None,
    fetcher: SourceFetcher,
) -> VerifiedContactResult:
    """Independently verify a finance contact against its public source URL."""
    if candidate.full_name is None:
        return make_not_found_contact("ai_reported_not_found")

    clean_name = " ".join(candidate.full_name.split())
    clean_title = sanitize_no_pii_text(" ".join(candidate.title.split()))
    clean_quote = sanitize_no_pii_text(candidate.evidence_quote)

    # Reject placeholder / non-human names masquerading as named contacts
    if clean_name.lower() in {"unknown", "n/a", "none", "tbd", "finance head", "cfo"}:
        return VerifiedContactResult(
            full_name=None,
            title=PLACEHOLDER_TITLE,
            employer=None,
            role_scope=None,
            profile_url=None,
            source_url=None,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.NOT_FOUND,
            review_status=ReviewStatus.REJECTED,
            accepted=False,
            reason_codes=["invalid_placeholder_name"],
            confidence_reason="Rejected placeholder name.",
        )

    if not candidate.source_url:
        return VerifiedContactResult(
            full_name=None,
            title=PLACEHOLDER_TITLE,
            employer=None,
            role_scope=None,
            profile_url=None,
            source_url=None,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.NOT_FOUND,
            review_status=ReviewStatus.REJECTED,
            accepted=False,
            reason_codes=["named_contact_missing_source_url"],
            confidence_reason="Named contact lacked an evidence source URL.",
        )

    # Reject non-buyer / unrelated roles up front
    if _NON_BUYER_ROLE_RE.search(clean_title) and not _BUYER_FINANCE_TITLE_RE.search(clean_title):
        return VerifiedContactResult(
            full_name=clean_name,
            title=clean_title,
            employer=candidate.employer,
            role_scope=candidate.role_scope,
            profile_url=candidate.profile_url,
            source_url=candidate.source_url,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.LOW,
            review_status=ReviewStatus.REJECTED,
            accepted=False,
            reason_codes=["unrelated_non_finance_role"],
            confidence_reason=f"Title '{clean_title}' is not a target finance buyer role.",
        )

    if not _BUYER_FINANCE_TITLE_RE.search(clean_title):
        return VerifiedContactResult(
            full_name=clean_name,
            title=clean_title,
            employer=candidate.employer,
            role_scope=candidate.role_scope,
            profile_url=candidate.profile_url,
            source_url=candidate.source_url,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.LOW,
            review_status=ReviewStatus.REJECTED,
            accepted=False,
            reason_codes=["non_target_finance_title"],
            confidence_reason=f"Title '{clean_title}' does not match target India finance leadership roles.",
        )

    # Fetch source URL safely (never bypass login walls or SSRF protections)
    fetch_res: FetchResult = fetcher.fetch(candidate.source_url)
    if not fetch_res.ok:
        if fetch_res.reason_code in {
            "ssrf_blocked",
            "unsupported_scheme",
            "unsafe_port",
            "embedded_credentials",
            "invalid_url",
            "dns_rebinding_detected",
        }:
            return VerifiedContactResult(
                full_name=clean_name,
                title=clean_title,
                employer=candidate.employer,
                role_scope=candidate.role_scope,
                profile_url=candidate.profile_url,
                source_url=candidate.source_url,
                ai_confidence=candidate.confidence,
                verified_confidence=ContactConfidence.LOW,
                review_status=ReviewStatus.REJECTED,
                accepted=False,
                reason_codes=[fetch_res.reason_code],
                confidence_reason="Source URL blocked by SSRF security controls.",
            )

        # Inaccessible profile/source (403, login wall, paywall, timeout):
        # Never mark as high/medium; downgrade to low & flag for human review.
        return VerifiedContactResult(
            full_name=clean_name,
            title=clean_title,
            employer=candidate.employer,
            role_scope=candidate.role_scope,
            profile_url=candidate.profile_url,
            source_url=candidate.source_url,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.LOW,
            review_status=ReviewStatus.PENDING,
            accepted=True,
            reason_codes=["inaccessible_source_needs_review", fetch_res.reason_code],
            confidence_reason=f"Source inaccessible ({fetch_res.reason_code}); cannot independently verify.",
            evidence_quote=clean_quote,
            evidence_date=candidate.evidence_date.isoformat() if candidate.evidence_date else None,
            needs_human_review=True,
        )

    evidence = extract_evidence(
        fetch_res.html_or_text,
        base_url=fetch_res.final_url or candidate.source_url,
        content_type=fetch_res.content_type,
    )
    full_text = f"{evidence.title}. {evidence.cleaned_excerpt}".strip()

    # 1. Person's name must appear in source content
    person_sentences = _find_person_sentences(clean_name, evidence)
    if not person_sentences:
        return VerifiedContactResult(
            full_name=clean_name,
            title=clean_title,
            employer=candidate.employer,
            role_scope=candidate.role_scope,
            profile_url=candidate.profile_url,
            source_url=candidate.source_url,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.LOW,
            review_status=ReviewStatus.REJECTED,
            accepted=False,
            reason_codes=["person_not_found_in_source"],
            confidence_reason="Candidate name was not found in the fetched source.",
        )

    person_context = " ".join(person_sentences)

    # 2. Check former employee / outdated title cues near person's name
    if _FORMER_ROLE_RE.search(person_context):
        return VerifiedContactResult(
            full_name=clean_name,
            title=clean_title,
            employer=candidate.employer,
            role_scope=candidate.role_scope,
            profile_url=candidate.profile_url,
            source_url=candidate.source_url,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.LOW,
            review_status=ReviewStatus.REJECTED,
            accepted=False,
            reason_codes=["former_employee_or_outdated_title"],
            confidence_reason="Source describes a former or outdated role.",
        )

    # 3. Check non-buyer role in source context (e.g., AI labeled recruiter/consultant as Finance Lead)
    if _NON_BUYER_ROLE_RE.search(person_context) and not _BUYER_FINANCE_TITLE_RE.search(person_context):
        return VerifiedContactResult(
            full_name=clean_name,
            title=clean_title,
            employer=candidate.employer,
            role_scope=candidate.role_scope,
            profile_url=candidate.profile_url,
            source_url=candidate.source_url,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.LOW,
            review_status=ReviewStatus.REJECTED,
            accepted=False,
            reason_codes=["unrelated_non_finance_role_in_source"],
            confidence_reason="Source describes a non-finance or external role.",
        )

    # 4. Check employer matches target company or documented subsidiary/parent
    comp_status, comp_reason = check_company_in_evidence(
        company_name=company_name,
        company_domain=company_domain,
        parent_company=parent_company,
        evidence=evidence,
    )
    if comp_status == "ambiguous" and comp_reason != "parent_subsidiary_ambiguous":
        target_aliases = normalize_company_aliases(company_name)
        domain_root = company_domain.split(".")[0].lower()
        if len(domain_root) >= 4:
            target_aliases.add(domain_root)
        if any(
            re.search(rf"\b{re.escape(alias)}\b", person_context.lower())
            for alias in target_aliases
            if len(alias) >= 3
        ):
            comp_status = "pass"
            comp_reason = "company_confirmed_with_person"
    if comp_status == "absent":
        return VerifiedContactResult(
            full_name=clean_name,
            title=clean_title,
            employer=candidate.employer,
            role_scope=candidate.role_scope,
            profile_url=candidate.profile_url,
            source_url=candidate.source_url,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.LOW,
            review_status=ReviewStatus.REJECTED,
            accepted=False,
            reason_codes=["wrong_employer_or_company_absent"],
            confidence_reason="Target company was not confirmed in contact source.",
        )

    # Check if candidate employer explicitly names a different firm or person_context ties person to another firm
    if candidate.employer and not _employers_compatible(
        candidate.employer, company_name, company_domain, parent_company
    ):
        return VerifiedContactResult(
            full_name=clean_name,
            title=clean_title,
            employer=candidate.employer,
            role_scope=candidate.role_scope,
            profile_url=candidate.profile_url,
            source_url=candidate.source_url,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.LOW,
            review_status=ReviewStatus.REJECTED,
            accepted=False,
            reason_codes=["wrong_employer"],
            confidence_reason=f"Employer '{candidate.employer}' does not match '{company_name}'.",
        )

    # 5. Check Global CFO without India/GCC responsibility
    has_india_scope_in_context = bool(
        _INDIA_SCOPE_RE.search(f"{clean_title} {person_context} {candidate.role_scope or ''}")
    )
    has_india_anywhere = bool(_INDIA_SCOPE_RE.search(full_text))
    if _GLOBAL_ONLY_CFO_RE.search(f"{clean_title} {person_context}") and not has_india_scope_in_context:
        return VerifiedContactResult(
            full_name=clean_name,
            title=clean_title,
            employer=candidate.employer,
            role_scope=candidate.role_scope,
            profile_url=candidate.profile_url,
            source_url=candidate.source_url,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.LOW,
            review_status=ReviewStatus.REJECTED,
            accepted=False,
            reason_codes=["global_cfo_without_india_scope"],
            confidence_reason="Global CFO without documented India/GCC finance responsibility.",
        )

    # 6. Check title evidence in source text
    title_in_source = bool(_BUYER_FINANCE_TITLE_RE.search(person_context))
    if not title_in_source and not _BUYER_FINANCE_TITLE_RE.search(full_text):
        return VerifiedContactResult(
            full_name=clean_name,
            title=clean_title,
            employer=candidate.employer,
            role_scope=candidate.role_scope,
            profile_url=candidate.profile_url,
            source_url=candidate.source_url,
            ai_confidence=candidate.confidence,
            verified_confidence=ContactConfidence.LOW,
            review_status=ReviewStatus.PENDING,
            accepted=True,
            reason_codes=["finance_title_not_confirmed_in_source"],
            confidence_reason="Person and company confirmed, but finance title was not explicitly confirmed in source.",
            evidence_quote=clean_quote or person_sentences[0][:240],
            evidence_date=candidate.evidence_date.isoformat() if candidate.evidence_date else None,
            needs_human_review=True,
        )

    # 7. Compute independent confidence (never copy AI confidence blindly)
    reason_codes: list[str] = []
    parent_ambiguous = comp_status == "ambiguous" or comp_reason == "parent_subsidiary_ambiguous"
    if parent_ambiguous:
        reason_codes.append("parent_subsidiary_ambiguous")

    has_date = candidate.evidence_date is not None or evidence.publication_date is not None
    if not has_date:
        reason_codes.append("missing_evidence_recency_date")

    if not has_india_scope_in_context:
        reason_codes.append("india_gcc_scope_implicit")

    if (
        not parent_ambiguous
        and title_in_source
        and (has_india_scope_in_context or has_india_anywhere)
        and has_date
    ):
        verified_conf = ContactConfidence.HIGH
        reason_codes.append("independent_evidence_confirmed")
        needs_review = False
        summary = "Accessible source confirms name, employer, buyer finance role, India/GCC scope, and recency."
    elif title_in_source and not parent_ambiguous:
        verified_conf = ContactConfidence.MEDIUM
        needs_review = True
        summary = "Identity and employer supported, but recency or India/GCC scope remains partially uncertain."
    else:
        verified_conf = ContactConfidence.LOW
        needs_review = True
        summary = "Partial evidence only (parent/subsidiary ambiguity or weak contextual title match)."

    resolved_date = (
        candidate.evidence_date.isoformat()
        if candidate.evidence_date
        else (evidence.publication_date.isoformat() if evidence.publication_date else None)
    )
    return VerifiedContactResult(
        full_name=clean_name,
        title=clean_title,
        employer=candidate.employer or company_name,
        role_scope=candidate.role_scope or ("India GCC" if has_india_scope_in_context else "Regional/Parent"),
        profile_url=candidate.profile_url,
        source_url=candidate.source_url,
        ai_confidence=candidate.confidence,
        verified_confidence=verified_conf,
        review_status=ReviewStatus.PENDING,
        accepted=True,
        reason_codes=reason_codes,
        confidence_reason=summary,
        evidence_quote=clean_quote or person_sentences[0][:240],
        evidence_date=resolved_date,
        needs_human_review=needs_review,
    )


def _find_person_sentences(full_name: str, evidence: ExtractedEvidence) -> list[str]:
    tokens = [re.escape(tok) for tok in re.findall(r"[a-zA-Z]{2,}", full_name)]
    if not tokens:
        return []
    full_pattern = re.compile(r"\b" + r"\s+".join(tokens) + r"\b", re.IGNORECASE)
    matches = [s for s in evidence.sentences if full_pattern.search(s)]
    if matches:
        return matches
    # Check title + excerpt fallback if sentence splitting missed headline boundary
    combined = f"{evidence.title}. {evidence.cleaned_excerpt}"
    if full_pattern.search(combined):
        return [combined[:400]]
    return []


def _employers_compatible(
    employer: str, company_name: str, company_domain: str, parent_company: str | None
) -> bool:
    emp_aliases = normalize_company_aliases(employer)
    target_aliases = normalize_company_aliases(company_name)
    if parent_company:
        target_aliases |= normalize_company_aliases(parent_company)
    domain_root = company_domain.split(".")[0].lower()
    if len(domain_root) >= 3:
        target_aliases.add(domain_root)
    if emp_aliases & target_aliases:
        return True
    # Allow documented/operating local subsidiary names led by parent brand (e.g. "Mars Wrigley India" -> "Mars", "DSV Air and Sea" -> "DSV")
    emp_clean = " ".join(re.findall(r"[a-z0-9&]+", employer.lower()))
    return any(
        len(t) >= 3 and re.search(rf"^{re.escape(t)}\b", emp_clean)
        for t in target_aliases
    )


def confidence_rank(confidence: str | ContactConfidence) -> int:
    """Numeric rank for selecting strongest contact."""
    val = confidence.value if isinstance(confidence, ContactConfidence) else str(confidence)
    return {"high": 3, "medium": 2, "low": 1, "not_found": 0}.get(val, 0)
