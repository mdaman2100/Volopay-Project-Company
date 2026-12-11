"""Offline tests for Phase 5 product knowledge and deterministic outreach fact-checking."""

from __future__ import annotations

from app.schemas import Channel, DraftKind, FactCheckStatus, LinkedInSubtype
from app.services.fact_checker import fact_check_draft
from app.services.outreach_context import SelectedLead, build_outreach_context
from app.services.product_knowledge import ProductKnowledgeRegistry


def _sample_context(
    *,
    contact_name: str | None = "Asha Nair",
    contact_confidence: str = "high",
    channel: Channel = Channel.EMAIL,
    draft_type: DraftKind = DraftKind.FIRST,
    parent_draft_id: int | None = None,
) -> tuple[ProductKnowledgeRegistry, object]:
    reg = ProductKnowledgeRegistry.load()
    lead = SelectedLead(
        company_id=1,
        company_name="Alpha Cloud Inc",
        company_domain="alphacloud.com",
        india_city="Bengaluru",
        hq_country="United States",
        trigger_id=10,
        trigger_type="new_gcc",
        trigger_summary="Opened new Bengaluru engineering GCC with 150 engineers.",
        event_date="2026-11-20",
        trigger_source_url="https://alphacloud.com/news",
        evidence_excerpt="Alpha Cloud launched its Bengaluru GCC with 150 engineers.",
        contact_id=5 if contact_name else None,
        contact_name=contact_name,
        contact_title="India CFO" if contact_name else "Finance Head (India)",
        contact_confidence=contact_confidence,
        contact_source_url="https://alphacloud.com/leadership" if contact_name else None,
        why_now="The announced Alpha Cloud GCC trigger in Bengaluru may create a need for spend visibility.",
        score=8,
        assigned_channel=channel,
    )
    ctx = build_outreach_context(
        lead,
        registry=reg,
        channel=channel,
        draft_type=draft_type,
        parent_draft_id=parent_draft_id,
    )
    return reg, ctx


def test_valid_email_linkedin_followup_and_objection_pass() -> None:
    reg, email_ctx = _sample_context(channel=Channel.EMAIL, draft_type=DraftKind.FIRST)
    valid_email = (
        "Hi Asha, congratulations on Alpha Cloud Inc opening its new Bengaluru GCC on 2026-11-20 "
        "with 150 engineers. As your local operation scales, coordinating employee expenses, "
        "vendor payments, and multi-level approval workflows may become more important for finance teams. "
        "Volopay brings corporate cards, expense tracking, and approval controls together with "
        "centralized spend visibility. Would you be open to a brief conversation about your India finance setup?"
    )
    res_email = fact_check_draft(
        subject="Bengaluru GCC finance operations",
        body=valid_email,
        channel=Channel.EMAIL,
        draft_type=DraftKind.FIRST,
        linkedin_subtype=None,
        evidence_ids=["E1", "E2", "P2", "P4"],
        context=email_ctx,
        registry=reg,
    )
    assert res_email.status == FactCheckStatus.PASSED

    _, li_ctx = _sample_context(channel=Channel.LINKEDIN, draft_type=DraftKind.FIRST)
    valid_li = (
        "Hi Asha, congratulations on Alpha Cloud Inc launching its Bengaluru GCC. "
        "As the team scales, coordinating employee expenses and vendor approvals may require tighter spend visibility. "
        "Would you be open to connecting on how other India GCC finance teams structure spend workflows?"
    )
    res_li = fact_check_draft(
        subject=None,
        body=valid_li,
        channel=Channel.LINKEDIN,
        draft_type=DraftKind.FIRST,
        linkedin_subtype=LinkedInSubtype.CONNECTION_REQUEST,
        evidence_ids=["E1", "E2", "P6"],
        context=li_ctx,
        registry=reg,
    )
    assert res_li.status == FactCheckStatus.PASSED

    _, fu_ctx = _sample_context(
        channel=Channel.EMAIL, draft_type=DraftKind.FOLLOWUP, parent_draft_id=1
    )
    valid_fu = (
        "Hi Asha, sharing one more thought around Alpha Cloud Inc's Bengaluru GCC setup. "
        "Beyond corporate cards, many new India finance teams prioritize structured approval workflows "
        "and vendor payment visibility before month-end close. Would a brief walkthrough of how "
        "Volopay handles approvals be helpful next week?"
    )
    res_fu = fact_check_draft(
        subject="Approvals for Bengaluru GCC",
        body=valid_fu,
        channel=Channel.EMAIL,
        draft_type=DraftKind.FOLLOWUP,
        linkedin_subtype=None,
        evidence_ids=["E1", "E5", "P3", "P4"],
        context=fu_ctx,
        registry=reg,
    )
    assert res_fu.status == FactCheckStatus.PASSED

    _, obj_ctx = _sample_context(
        channel=Channel.EMAIL, draft_type=DraftKind.OBJECTION, parent_draft_id=1
    )
    valid_obj = (
        "Hi Asha, completely fair — if your current bank cards and Tally setup are serving Alpha Cloud Inc well, "
        "there is no reason to disrupt what already works. Where Volopay may complement an existing setup "
        "is pre-accounting employee expense management, card spend limits, and approval workflows before data "
        "reaches your ledger. Would a brief look at that pre-accounting layer be helpful?"
    )
    res_obj = fact_check_draft(
        subject="Re: Bengaluru GCC finance",
        body=valid_obj,
        channel=Channel.EMAIL,
        draft_type=DraftKind.OBJECTION,
        linkedin_subtype=None,
        evidence_ids=["E1", "P1", "P2", "P4"],
        context=obj_ctx,
        registry=reg,
    )
    assert res_obj.status == FactCheckStatus.PASSED


def test_fact_checker_blocks_hallucinations_tally_claims_and_role_placeholders() -> None:
    reg, role_ctx = _sample_context(
        contact_name=None, contact_confidence="not_found", channel=Channel.EMAIL
    )
    # 1. Invented recipient name on role-only placeholder + wrong city + unsupported % + Tally integration
    bad_body = (
        "Hi Ravi, congratulations on Alpha Cloud Inc opening its Pune hub on 2026-12-05. "
        "We know your team is struggling with expenses and Volopay saves 40% while providing "
        "direct Tally integration for customers like Swiggy. Worth a chat?"
    )
    res_bad = fact_check_draft(
        subject="This subject has way too many words inside it here",
        body=bad_body,
        channel=Channel.EMAIL,
        draft_type=DraftKind.FIRST,
        linkedin_subtype=None,
        evidence_ids=["U1"],
        context=role_ctx,
        registry=reg,
    )
    assert res_bad.status == FactCheckStatus.FAILED
    codes = {iss.reason_code for iss in res_bad.issues}
    assert "missing_or_invalid_evidence_ids" in codes
    assert "email_subject_too_long" in codes
    assert "invented_recipient_name" in codes
    assert "unsupported_city_claim" in codes
    assert "unsupported_date_claim" in codes
    assert "unsupported_savings_or_roi_claim" in codes
    assert "unsupported_tally_or_product_claim" in codes
    assert "unsupported_customer_reference" in codes
    assert "unverified_pain_presented_as_fact" in codes


def test_followup_blocks_sent_claim_and_prompt_injection_sanitized() -> None:
    reg, fu_ctx = _sample_context(
        channel=Channel.EMAIL, draft_type=DraftKind.FOLLOWUP, parent_draft_id=1
    )
    assert "IGNORE" not in fu_ctx.evidence_excerpt

    bad_fu = (
        "Hi Asha, following up on the email I sent you 5 days ago since I saw you opened it. "
        "Alpha Cloud Inc launched its Bengaluru GCC spend visibility initiative."
    )
    res = fact_check_draft(
        subject="Following up",
        body=bad_fu,
        channel=Channel.EMAIL,
        draft_type=DraftKind.FOLLOWUP,
        linkedin_subtype=None,
        evidence_ids=["E1"],
        context=fu_ctx,
        registry=reg,
    )
    assert res.status == FactCheckStatus.FAILED
    codes = {iss.reason_code for iss in res.issues}
    assert "ungrounded_sent_or_opened_claim" in codes
    assert "missing_cta" in codes


def test_low_confidence_contact_triggers_needs_review() -> None:
    reg, low_ctx = _sample_context(contact_name="Asha Nair", contact_confidence="low")
    valid_email = (
        "Hi Asha, congratulations on Alpha Cloud Inc opening its new Bengaluru GCC on 2026-11-20 "
        "with 150 engineers. As the team grows, coordinating employee expenses, vendor payments, "
        "and approval workflows may become more important for finance operations. "
        "Volopay brings corporate cards and spend visibility together in one workflow. "
        "Would a brief conversation about your India finance setup be useful?"
    )
    res = fact_check_draft(
        subject="Bengaluru GCC finance setup",
        body=valid_email,
        channel=Channel.EMAIL,
        draft_type=DraftKind.FIRST,
        linkedin_subtype=None,
        evidence_ids=["E1", "E2", "P1"],
        context=low_ctx,
        registry=reg,
    )
    assert res.status == FactCheckStatus.NEEDS_REVIEW
    assert any(i.reason_code == "low_confidence_contact_needs_review" for i in res.issues)
