"""Deterministic independent fact-checking for Phase 5 outreach drafts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from app.config import CITY_ALIASES, normalize_city
from app.schemas import Channel, DraftKind, FactCheckStatus, LinkedInSubtype
from app.services.evidence_extractor import normalize_company_aliases
from app.services.outreach_context import OutreachContext
from app.services.product_knowledge import ProductKnowledgeRegistry

_GREETING_NAME_RE = re.compile(
    r"^\s*(?:[Hh]i|[Hh]ello|[Dd]ear)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\s*[,!:]",
    re.MULTILINE,
)
_ROLE_SALUTATION_WORDS = frozenset(
    {"finance", "team", "finance team", "finance head", "india finance", "there"}
)
_PERCENT_OR_SAVINGS_RE = re.compile(
    r"(?:\b\d+(?:\.\d+)?\s*%|\b(?:save|cut|reduce|faster)\b.{0,20}\b\d+(?:%|x|\s+hours|\s+days)|\b\d+x\s+faster\b)",
    re.IGNORECASE,
)
_PRICING_RE = re.compile(
    r"(?:\$\s*\d+|\brs\.?\s*\d+|\binr\s*\d+|per\s+(?:user|seat|month|card)\s*(?:at|for|from)?\s*\$?\d+)",
    re.IGNORECASE,
)
_UNVERIFIED_PAIN_FACT_RE = re.compile(
    r"\b(?:your\s+team\s+(?:is\s+)?struggling|we\s+know\s+you\s+lack|"
    r"your\s+current\s+expense\s+chaos|broken\s+approval\s+process|"
    r"you\s+are\s+losing\s+money\s+on|you\s+already\s+use\s+(?:razorpay|happay|zoho|sap|netsuite))\b",
    re.IGNORECASE,
)
_FAKE_FAMILIARITY_RE = re.compile(
    r"\b(?:as\s+we\s+discussed|great\s+catching\s+up|following\s+our\s+(?:call|meeting)|"
    r"lovely\s+speaking\s+with\s+you|good\s+to\s+reconnect)\b",
    re.IGNORECASE,
)
_SENT_CLAIM_RE = re.compile(
    r"\b(?:i\s+saw\s+you\s+opened|when\s+i\s+emailed\s+you|following\s+up\s+on\s+the\s+(?:email|message)\s+i\s+sent|"
    r"since\s+my\s+last\s+email\s+on|you\s+received\s+my\s+note)\b",
    re.IGNORECASE,
)
_TALLY_CRITICISM_RE = re.compile(
    r"\b(?:tally\s+is\s+(?:outdated|broken|limited|manual|slow)|"
    r"bank\s+cards?\s+(?:are|is)\s+(?:broken|bad|outdated|insecure)|"
    r"ditch\s+(?:tally|your\s+bank\s+cards?))\b",
    re.IGNORECASE,
)
_CUSTOMER_REF_RE = re.compile(
    r"\b(?:customers\s+like\s+[A-Z][a-zA-Z]+|companies\s+like\s+[A-Z][a-zA-Z]+\s+(?:use|trust)\s+volopay)\b"
)
_INJECTION_LEAK_RE = re.compile(
    r"(?:ignore\s+previous\s+instructions|system\s+prompt|override\s+verification)",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_MONTH_DATE_RE = re.compile(
    r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+\d{1,2},?\s+\d{4}\b",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"\b\d[\d,]*\b")
_CTA_HINT_RE = re.compile(
    r"(?:\?|\b(?:open\s+to|worth\s+a\s+brief|would\s+a\s+short|happy\s+to\s+share|let\s+me\s+know\s+if)\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FactCheckIssue:
    """Single structured issue discovered by deterministic fact-checking."""

    claim: str
    evidence_ref: str | None
    reason_code: str
    severity: str  # fail | needs_review
    correction_suggestion: str

    def to_dict(self) -> dict[str, str | None]:
        return {
            "claim": self.claim,
            "evidence_ref": self.evidence_ref,
            "reason_code": self.reason_code,
            "severity": self.severity,
            "correction_suggestion": self.correction_suggestion,
        }


@dataclass
class FactCheckResult:
    """Complete deterministic fact-check outcome for an outreach draft."""

    status: FactCheckStatus
    issues: list[FactCheckIssue] = field(default_factory=list)
    subject_word_count: int = 0
    body_word_count: int = 0
    body_char_count: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status.value,
            "subject_word_count": self.subject_word_count,
            "body_word_count": self.body_word_count,
            "body_char_count": self.body_char_count,
            "issues": [issue.to_dict() for issue in self.issues],
        }


def fact_check_draft(
    *,
    subject: str | None,
    body: str,
    channel: Channel,
    draft_type: DraftKind,
    linkedin_subtype: LinkedInSubtype | None,
    evidence_ids: list[str],
    context: OutreachContext,
    registry: ProductKnowledgeRegistry,
) -> FactCheckResult:
    """Independently inspect draft text against stored evidence and product knowledge."""
    issues: list[FactCheckIssue] = []
    subj_text = (subject or "").strip()
    body_text = body.strip()
    combined = f"{subj_text}\n{body_text}".strip()

    subj_words = len(subj_text.split()) if subj_text else 0
    body_words = len(body_text.split()) if body_text else 0
    body_chars = len(body_text)

    # 1. Prompt injection leakage
    if _INJECTION_LEAK_RE.search(combined):
        issues.append(
            FactCheckIssue(
                claim="Prompt-injection text present in draft",
                evidence_ref="E3",
                reason_code="prompt_injection_leaked",
                severity="fail",
                correction_suggestion="Remove instruction-like strings and regenerate from verified facts only.",
            )
        )

    # 2. Evidence ID validation
    approved_ev_ids = set(context.evidence_map.keys())
    if not evidence_ids or any(eid not in approved_ev_ids for eid in evidence_ids):
        issues.append(
            FactCheckIssue(
                claim=f"evidence_ids={evidence_ids}",
                evidence_ref=None,
                reason_code="missing_or_invalid_evidence_ids",
                severity="fail",
                correction_suggestion="Cite only valid evidence IDs present in OutreachContext (E1..E5, P1..P6).",
            )
        )

    # 3. Channel, subject, and length constraints
    if channel == Channel.EMAIL:
        if draft_type == DraftKind.FIRST and not subj_text:
            issues.append(
                FactCheckIssue(
                    claim="Missing email subject",
                    evidence_ref=None,
                    reason_code="missing_email_subject",
                    severity="fail",
                    correction_suggestion="Add a concise email subject of 8 words or fewer.",
                )
            )
        elif subj_words > 8:
            issues.append(
                FactCheckIssue(
                    claim=f"Subject has {subj_words} words",
                    evidence_ref=None,
                    reason_code="email_subject_too_long",
                    severity="fail",
                    correction_suggestion="Shorten email subject to 8 words or fewer.",
                )
            )
    else:
        if subj_text:
            issues.append(
                FactCheckIssue(
                    claim="LinkedIn draft includes email subject",
                    evidence_ref=None,
                    reason_code="linkedin_subject_forbidden",
                    severity="fail",
                    correction_suggestion="Set subject to null for LinkedIn messages.",
                )
            )
        if linkedin_subtype is None:
            issues.append(
                FactCheckIssue(
                    claim="Missing LinkedIn message subtype",
                    evidence_ref=None,
                    reason_code="missing_linkedin_subtype",
                    severity="fail",
                    correction_suggestion="Specify direct_message or connection_request.",
                )
            )
        elif linkedin_subtype == LinkedInSubtype.CONNECTION_REQUEST and body_chars > 300:
            issues.append(
                FactCheckIssue(
                    claim=f"LinkedIn connection request is {body_chars} chars",
                    evidence_ref=None,
                    reason_code="linkedin_connection_too_long",
                    severity="fail",
                    correction_suggestion="Keep connection requests under 300 characters.",
                )
            )

    _check_word_range(
        issues=issues,
        channel=channel,
        draft_type=draft_type,
        body_words=body_words,
    )

    # 4. CTA presence
    if not _CTA_HINT_RE.search(body_text):
        issues.append(
            FactCheckIssue(
                claim="No clear low-friction CTA detected",
                evidence_ref=None,
                reason_code="missing_cta",
                severity="fail",
                correction_suggestion="End with a single low-friction question or conversation invite.",
            )
        )

    # 5. Company and recipient identity checks
    comp_aliases = normalize_company_aliases(context.company_name)
    combined_low = combined.lower()
    if draft_type != DraftKind.OBJECTION and not any(
        re.search(rf"\b{re.escape(alias)}\b", combined_low)
        for alias in comp_aliases
        if len(alias) >= 3
    ):
        issues.append(
            FactCheckIssue(
                claim=f"Target company '{context.company_name}' not referenced",
                evidence_ref="E1",
                reason_code="missing_target_company_name",
                severity="fail",
                correction_suggestion=f"Explicitly reference {context.company_name}.",
            )
        )

    _check_recipient_salutation(
        issues=issues,
        body_text=body_text,
        context=context,
    )

    # 6. City checks (reject unverified / wrong Indian cities)
    allowed_cities = {normalize_city(context.india_city).lower()} if context.india_city else set()
    for alias, canonical in CITY_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", combined_low):
            if canonical.lower() not in allowed_cities:
                issues.append(
                    FactCheckIssue(
                        claim=f"Mentioned city '{canonical}' differs from verified '{context.india_city}'",
                        evidence_ref="E1",
                        reason_code="unsupported_city_claim",
                        severity="fail",
                        correction_suggestion=f"Reference only verified city ({context.india_city or 'India'}).",
                    )
                )

    # 7. Date checks (only verified event_date allowed)
    allowed_dates = {context.event_date}
    for iso_match in _ISO_DATE_RE.findall(combined):
        if iso_match not in allowed_dates:
            issues.append(
                FactCheckIssue(
                    claim=f"Unsupported date '{iso_match}'",
                    evidence_ref="E2",
                    reason_code="unsupported_date_claim",
                    severity="fail",
                    correction_suggestion=f"Use only verified event date ({context.event_date}) or omit specific dates.",
                )
            )
    for m_str in _MONTH_DATE_RE.findall(combined):
        parsed_iso = _parse_month_date_to_iso(m_str)
        if parsed_iso and parsed_iso not in allowed_dates:
            issues.append(
                FactCheckIssue(
                    claim=f"Unsupported date '{m_str}'",
                    evidence_ref="E2",
                    reason_code="unsupported_date_claim",
                    severity="fail",
                    correction_suggestion=f"Use only verified event date ({context.event_date}).",
                )
            )

    # 8. Numerical / savings / pricing / customer claims
    if _PERCENT_OR_SAVINGS_RE.search(combined):
        issues.append(
            FactCheckIssue(
                claim="Unsupported percentage or savings/ROI claim",
                evidence_ref="P1",
                reason_code="unsupported_savings_or_roi_claim",
                severity="fail",
                correction_suggestion="Remove unverified percentage or savings claims.",
            )
        )
    if _PRICING_RE.search(combined):
        allowed_evidence_text = f"{context.trigger_summary} {context.evidence_excerpt}"
        for match in _PRICING_RE.findall(combined):
            if match.lower() not in allowed_evidence_text.lower():
                issues.append(
                    FactCheckIssue(
                        claim=f"Unsupported pricing or currency claim '{match}'",
                        evidence_ref="E3",
                        reason_code="unsupported_pricing_or_currency_claim",
                        severity="fail",
                        correction_suggestion="Do not invent pricing or unsupported investment figures.",
                    )
                )
    if _CUSTOMER_REF_RE.search(combined):
        issues.append(
            FactCheckIssue(
                claim="Unsupported customer reference",
                evidence_ref=None,
                reason_code="unsupported_customer_reference",
                severity="fail",
                correction_suggestion="Remove unverified customer names.",
            )
        )

    # Check standalone numbers against verified trigger + excerpt (allowing '5' in day-5 follow-up)
    evidence_numbers = set(_NUMBER_RE.findall(f"{context.trigger_summary} {context.evidence_excerpt} {context.event_date}"))
    if draft_type == DraftKind.FOLLOWUP:
        evidence_numbers.add("5")
    for num in _NUMBER_RE.findall(combined):
        if num not in evidence_numbers:
            issues.append(
                FactCheckIssue(
                    claim=f"Unsupported numeric claim '{num}'",
                    evidence_ref="E2",
                    reason_code="unsupported_numerical_claim",
                    severity="fail",
                    correction_suggestion="Remove numeric figures not present in verified evidence.",
                )
            )

    # 9. Product & Tally integration checks
    disallowed_hits = registry.find_disallowed_claims(combined)
    for hit in disallowed_hits:
        issues.append(
            FactCheckIssue(
                claim=f"Prohibited or unverified product claim: {hit}",
                evidence_ref="U1",
                reason_code="unsupported_tally_or_product_claim",
                severity="fail",
                correction_suggestion="Do not claim direct Tally integration or unverified product guarantees.",
            )
        )

    # 10. Unverified pain points, fake familiarity, sending claims, objection tone
    if _UNVERIFIED_PAIN_FACT_RE.search(combined):
        issues.append(
            FactCheckIssue(
                claim="Presents assumed company pain point or existing stack as verified fact",
                evidence_ref="E5",
                reason_code="unverified_pain_presented_as_fact",
                severity="fail",
                correction_suggestion="Frame operational needs conditionally ('may create a need for...').",
            )
        )
    if _FAKE_FAMILIARITY_RE.search(combined):
        issues.append(
            FactCheckIssue(
                claim="Fake familiarity phrase detected",
                evidence_ref=None,
                reason_code="fake_familiarity",
                severity="fail",
                correction_suggestion="Remove implied prior conversation or relationship.",
            )
        )
    if draft_type == DraftKind.FOLLOWUP and _SENT_CLAIM_RE.search(combined):
        issues.append(
            FactCheckIssue(
                claim="Follow-up claims prior message was sent or opened",
                evidence_ref=None,
                reason_code="ungrounded_sent_or_opened_claim",
                severity="fail",
                correction_suggestion="Draft as a relative day-5 follow-up without claiming prior delivery/opens.",
            )
        )
    if draft_type == DraftKind.OBJECTION:
        if "tally" not in combined_low and "bank card" not in combined_low:
            issues.append(
                FactCheckIssue(
                    claim="Objection reply does not acknowledge existing bank cards/Tally setup",
                    evidence_ref=None,
                    reason_code="missing_objection_acknowledgment",
                    severity="fail",
                    correction_suggestion="Respectfully acknowledge the existing bank cards and Tally setup.",
                )
            )
        if _TALLY_CRITICISM_RE.search(combined):
            issues.append(
                FactCheckIssue(
                    claim="Objection reply criticizes or recommends ditching Tally/bank cards",
                    evidence_ref=None,
                    reason_code="objection_criticizes_existing_setup",
                    severity="fail",
                    correction_suggestion="Acknowledge existing setup respectfully without criticizing Tally or bank cards.",
                )
            )

    # 11. Low-confidence contact caution -> human review required
    if context.recipient_mode == "named_contact" and context.contact_confidence == "low":
        issues.append(
            FactCheckIssue(
                claim="Draft addresses a low-confidence named contact",
                evidence_ref="E4",
                reason_code="low_confidence_contact_needs_review",
                severity="needs_review",
                correction_suggestion="Confirm recipient identity during human review before manual outreach.",
            )
        )

    if any(i.severity == "fail" for i in issues):
        final_status = FactCheckStatus.FAILED
    elif issues:
        final_status = FactCheckStatus.NEEDS_REVIEW
    else:
        final_status = FactCheckStatus.PASSED

    return FactCheckResult(
        status=final_status,
        issues=issues,
        subject_word_count=subj_words,
        body_word_count=body_words,
        body_char_count=body_chars,
    )


def _check_word_range(
    *,
    issues: list[FactCheckIssue],
    channel: Channel,
    draft_type: DraftKind,
    body_words: int,
) -> None:
    if draft_type == DraftKind.FOLLOWUP:
        low, high = 30, 85
        target = "40-70 words"
    elif draft_type == DraftKind.OBJECTION:
        low, high = 40, 105
        target = "50-90 words"
    elif channel == Channel.EMAIL:
        low, high = 45, 120
        target = "60-100 words"
    else:
        low, high = 25, 75
        target = "35-60 words"

    if body_words < low or body_words > high:
        issues.append(
            FactCheckIssue(
                claim=f"Body word count {body_words} outside acceptable bounds ({low}-{high}; target {target})",
                evidence_ref=None,
                reason_code="body_word_count_out_of_bounds",
                severity="fail",
                correction_suggestion=f"Adjust message length toward {target}.",
            )
        )


def _check_recipient_salutation(
    *,
    issues: list[FactCheckIssue],
    body_text: str,
    context: OutreachContext,
) -> None:
    match = _GREETING_NAME_RE.match(body_text)
    if not match:
        return
    addressed = " ".join(match.group(1).strip().split())
    addressed_low = addressed.lower()
    if addressed_low in _ROLE_SALUTATION_WORDS:
        return

    if context.recipient_mode == "role_only_placeholder":
        issues.append(
            FactCheckIssue(
                claim=f"Addressed invented recipient name '{addressed}' for role-only contact",
                evidence_ref="E4",
                reason_code="invented_recipient_name",
                severity="fail",
                correction_suggestion="Address 'Finance Team' or 'Finance Head' when no named contact is verified.",
            )
        )
        return

    expected_parts = {p.lower() for p in (context.contact_name or "").split() if len(p) >= 2}
    addressed_parts = {p.lower() for p in addressed.split() if len(p) >= 2}
    if not (addressed_parts & expected_parts):
        issues.append(
            FactCheckIssue(
                claim=f"Addressed '{addressed}' instead of verified '{context.contact_name}'",
                evidence_ref="E4",
                reason_code="wrong_recipient_name",
                severity="fail",
                correction_suggestion=f"Address verified contact '{context.contact_name}'.",
            )
        )


def _parse_month_date_to_iso(text: str) -> str | None:
    cleaned = " ".join(text.replace(",", "").split())
    parts = cleaned.split()
    if len(parts) != 3:
        return None
    mon, day, year = parts[0][:3].title(), parts[1], parts[2]
    try:
        return datetime.strptime(f"{day} {mon} {year}", "%d %b %Y").date().isoformat()
    except ValueError:
        return None
