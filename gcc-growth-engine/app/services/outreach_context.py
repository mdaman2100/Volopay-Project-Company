"""Lead selection and minimal, evidence-tagged outreach context builder."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from app.config import Settings, resolve_timezone
from app.schemas import Channel, DraftKind
from app.services.contact_verification import PLACEHOLDER_TITLE, confidence_rank
from app.services.lead_scoring import score_company_lead
from app.services.product_knowledge import ProductCapability, ProductKnowledgeRegistry
from app.services.why_now import generate_why_now

_INJECTION_CLEAN_RE = re.compile(
    r"(?:ignore\s+(?:all\s+)?previous\s+instructions|system\s+prompt|override\s+verification|mark\s+(?:this|all)\s+as\s+verified)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class EvidenceItem:
    """Stable evidence unit passed to outreach generation and fact-checking."""

    evidence_id: str
    kind: str  # verified_fact | hypothesis | approved_capability
    summary: str
    source_url: str | None = None


@dataclass
class SelectedLead:
    """Qualified company selected for Phase 5 outreach generation."""

    company_id: int
    company_name: str
    company_domain: str
    india_city: str | None
    hq_country: str | None
    trigger_id: int
    trigger_type: str
    trigger_summary: str
    event_date: str
    trigger_source_url: str
    evidence_excerpt: str
    contact_id: int | None
    contact_name: str | None
    contact_title: str
    contact_confidence: str
    contact_source_url: str | None
    why_now: str
    score: int
    assigned_channel: Channel


@dataclass
class LeadSelectionResult:
    """Selected qualified leads plus shortfall metadata."""

    leads: list[SelectedLead]
    requested_limit: int
    shortfall: int
    excluded_reasons: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class OutreachContext:
    """Minimal, injection-sanitized context for generating and fact-checking one draft."""

    company_id: int
    company_name: str
    company_domain: str
    india_city: str | None
    trigger_id: int
    trigger_summary: str
    event_date: str
    trigger_source_url: str
    evidence_excerpt: str
    contact_id: int | None
    contact_name: str | None
    contact_title: str
    contact_confidence: str
    contact_source_url: str | None
    recipient_mode: str  # named_contact | role_only_placeholder
    salutation_target: str
    why_now_hypothesis: str
    channel: Channel
    draft_type: DraftKind
    evidence_items: list[EvidenceItem]
    approved_capabilities: list[ProductCapability]
    parent_draft_id: int | None = None
    parent_subject: str | None = None
    parent_body: str | None = None
    context_hash: str = ""

    @property
    def evidence_map(self) -> dict[str, EvidenceItem]:
        return {item.evidence_id: item for item in self.evidence_items}

    def to_snapshot(self) -> dict[str, Any]:
        return {
            "company_id": self.company_id,
            "company_name": self.company_name,
            "india_city": self.india_city,
            "trigger_id": self.trigger_id,
            "event_date": self.event_date,
            "trigger_source_url": self.trigger_source_url,
            "contact_id": self.contact_id,
            "contact_name": self.contact_name,
            "contact_title": self.contact_title,
            "contact_confidence": self.contact_confidence,
            "recipient_mode": self.recipient_mode,
            "channel": self.channel.value,
            "draft_type": self.draft_type.value,
            "parent_draft_id": self.parent_draft_id,
            "evidence_ids": [e.evidence_id for e in self.evidence_items],
            "context_hash": self.context_hash,
        }


def allocate_channels(
    count: int,
    *,
    explicit_channel: Channel | None = None,
    channel_overrides: dict[int, Channel] | None = None,
    company_ids: list[int] | None = None,
) -> list[Channel]:
    """Allocate channels ensuring at least two channels across 2-5 first-touch drafts."""
    if count <= 0:
        return []
    if explicit_channel is not None:
        return [explicit_channel] * count

    # Default allocation for 5: 3 email + 2 linkedin; for 2..4: mix email & linkedin.
    default_pattern = [
        Channel.EMAIL,
        Channel.EMAIL,
        Channel.EMAIL,
        Channel.LINKEDIN,
        Channel.LINKEDIN,
    ]
    if count == 2:
        base = [Channel.EMAIL, Channel.LINKEDIN]
    elif count == 3:
        base = [Channel.EMAIL, Channel.EMAIL, Channel.LINKEDIN]
    elif count == 4:
        base = [Channel.EMAIL, Channel.EMAIL, Channel.LINKEDIN, Channel.LINKEDIN]
    else:
        base = [default_pattern[i % len(default_pattern)] for i in range(count)]

    if channel_overrides and company_ids:
        for idx, cid in enumerate(company_ids[:count]):
            if cid in channel_overrides:
                base[idx] = channel_overrides[cid]
    return base


def select_qualified_leads(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    company_id: int | None = None,
    limit: int = 5,
    as_of_date: date | None = None,
    explicit_channel: Channel | None = None,
    channel_overrides: dict[int, Channel] | None = None,
) -> LeadSelectionResult:
    """Select up to limit distinct qualified companies with verified in-window triggers."""
    has_companies = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'companies';"
    ).fetchone()
    if has_companies is None:
        return LeadSelectionResult(leads=[], requested_limit=limit, shortfall=limit)

    effective_date = (
        as_of_date or datetime.now(resolve_timezone(settings.research_timezone)).date()
    )
    where = "WHERE id = ?" if company_id is not None else ""
    params: tuple[Any, ...] = (company_id,) if company_id is not None else ()
    companies = conn.execute(
        f"SELECT id, name, domain, hq_country, india_city, why_now FROM companies {where} ORDER BY id ASC;",
        params,
    ).fetchall()

    qualified_pool: list[SelectedLead] = []
    excluded: list[dict[str, Any]] = []

    for comp in companies:
        cid = int(comp["id"])
        triggers = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, trigger_type, summary, event_date, source_url, verification_status, verify_notes
                FROM triggers
                WHERE company_id = ?
                ORDER BY id ASC;
                """,
                (cid,),
            ).fetchall()
        ]
        contact_row = conn.execute(
            """
            SELECT id, full_name, title, source_url, confidence, review_status
            FROM contacts
            WHERE company_id = ? AND review_status != 'rejected'
            ORDER BY
                CASE review_status WHEN 'approved' THEN 2 ELSE 1 END DESC,
                CASE confidence WHEN 'high' THEN 3 WHEN 'medium' THEN 2 WHEN 'low' THEN 1 ELSE 0 END DESC,
                id ASC
            LIMIT 1;
            """,
            (cid,),
        ).fetchone()
        contact = dict(contact_row) if contact_row is not None else None

        best_trig: dict[str, Any] | None = None
        best_eval = None
        reasons: list[str] = []
        for trig in triggers:
            ev = score_company_lead(
                company_city=comp["india_city"],
                trigger=trig,
                contact=contact,
                as_of_date=effective_date,
                window_days=settings.window_days,
            )
            if not ev.eligible:
                if ev.ineligible_reason:
                    reasons.append(ev.ineligible_reason)
                continue
            if best_eval is None or ev.total_score > best_eval.total_score:
                best_eval = ev
                best_trig = trig

        if best_eval is None or best_trig is None:
            excluded.append(
                {
                    "company_id": cid,
                    "company_name": str(comp["name"]),
                    "reason": reasons[0] if reasons else "no_verified_trigger",
                }
            )
            continue

        excerpt = _extract_clean_excerpt(best_trig.get("verify_notes"))
        why_now_text = str(comp["why_now"] or "").strip()
        if not why_now_text:
            why_now_text = generate_why_now(
                company_name=str(comp["name"]),
                india_city=best_eval.verified_city or comp["india_city"],
                hq_country=comp["hq_country"],
                trigger_id=int(best_trig["id"]),
                trigger_type=str(best_trig["trigger_type"]),
                trigger_summary=str(best_trig["summary"]),
                event_date=str(best_trig["event_date"]),
                trigger_source_url=str(best_trig["source_url"]),
                has_size_or_investment_signal=best_eval.has_verified_scale_signal,
            ).sentence

        qualified_pool.append(
            SelectedLead(
                company_id=cid,
                company_name=str(comp["name"]),
                company_domain=str(comp["domain"]),
                india_city=best_eval.verified_city or comp["india_city"],
                hq_country=comp["hq_country"],
                trigger_id=int(best_trig["id"]),
                trigger_type=str(best_trig["trigger_type"]),
                trigger_summary=str(best_trig["summary"]),
                event_date=str(best_trig["event_date"]),
                trigger_source_url=str(best_trig["source_url"]),
                evidence_excerpt=excerpt,
                contact_id=int(contact["id"]) if contact else None,
                contact_name=contact["full_name"] if contact else None,
                contact_title=str(contact["title"]) if contact else PLACEHOLDER_TITLE,
                contact_confidence=str(contact["confidence"]) if contact else "not_found",
                contact_source_url=contact["source_url"] if contact else None,
                why_now=why_now_text,
                score=best_eval.total_score,
                assigned_channel=Channel.EMAIL,
            )
        )

    # Prefer higher scores, high-confidence named contacts, newer dates, stable company_id
    qualified_pool.sort(
        key=lambda l: (
            -l.score,
            -(1 if l.contact_name else 0),
            -confidence_rank(l.contact_confidence),
            -date.fromisoformat(l.event_date).toordinal(),
            l.company_id,
        )
    )

    selected = qualified_pool[:limit]
    channels = allocate_channels(
        len(selected),
        explicit_channel=explicit_channel,
        channel_overrides=channel_overrides,
        company_ids=[l.company_id for l in selected],
    )
    for lead, ch in zip(selected, channels):
        lead.assigned_channel = ch

    return LeadSelectionResult(
        leads=selected,
        requested_limit=limit,
        shortfall=max(0, limit - len(selected)),
        excluded_reasons=excluded,
    )


def build_outreach_context(
    lead: SelectedLead,
    *,
    registry: ProductKnowledgeRegistry,
    channel: Channel,
    draft_type: DraftKind,
    parent_draft_id: int | None = None,
    parent_subject: str | None = None,
    parent_body: str | None = None,
) -> OutreachContext:
    """Build a minimal, injection-sanitized, evidence-tagged context for one draft."""
    is_named = bool(lead.contact_name and lead.contact_confidence != "not_found")
    recipient_mode = "named_contact" if is_named else "role_only_placeholder"
    salutation_target = (
        str(lead.contact_name) if is_named else "Finance Team"
    )

    clean_excerpt = _sanitize_untrusted_text(lead.evidence_excerpt)
    clean_why_now = _sanitize_untrusted_text(lead.why_now)

    evidence_items: list[EvidenceItem] = [
        EvidenceItem(
            evidence_id="E1",
            kind="verified_fact",
            summary=f"Company: {lead.company_name} ({lead.company_domain}); India city: {lead.india_city or 'India'}",
            source_url=lead.trigger_source_url,
        ),
        EvidenceItem(
            evidence_id="E2",
            kind="verified_fact",
            summary=f"Verified GCC trigger on {lead.event_date}: {lead.trigger_summary}",
            source_url=lead.trigger_source_url,
        ),
    ]
    if clean_excerpt:
        evidence_items.append(
            EvidenceItem(
                evidence_id="E3",
                kind="verified_fact",
                summary=f"Source excerpt: {clean_excerpt[:450]}",
                source_url=lead.trigger_source_url,
            )
        )
    contact_desc = (
        f"Verified contact: {lead.contact_name}, {lead.contact_title} (confidence={lead.contact_confidence})"
        if is_named
        else f"No named contact verified; role-only placeholder: {lead.contact_title} (confidence={lead.contact_confidence})"
    )
    evidence_items.append(
        EvidenceItem(
            evidence_id="E4",
            kind="verified_fact",
            summary=contact_desc,
            source_url=lead.contact_source_url,
        )
    )
    evidence_items.append(
        EvidenceItem(
            evidence_id="E5",
            kind="hypothesis",
            summary=f"HYPOTHESIS (not a verified fact): {clean_why_now}",
            source_url=lead.trigger_source_url,
        )
    )

    approved_caps = registry.approved_capabilities()
    for cap in approved_caps:
        evidence_items.append(
            EvidenceItem(
                evidence_id=cap.id,
                kind="approved_capability",
                summary=cap.approved_statement,
                source_url=cap.source_ref,
            )
        )

    hash_input = json.dumps(
        {
            "company_id": lead.company_id,
            "trigger_id": lead.trigger_id,
            "contact_id": lead.contact_id,
            "contact_name": lead.contact_name,
            "event_date": lead.event_date,
            "india_city": lead.india_city,
            "channel": channel.value,
            "draft_type": draft_type.value,
            "parent_draft_id": parent_draft_id if draft_type != DraftKind.FIRST else None,
            "capabilities": [c.id for c in approved_caps],
        },
        sort_keys=True,
    )
    context_hash = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()

    return OutreachContext(
        company_id=lead.company_id,
        company_name=lead.company_name,
        company_domain=lead.company_domain,
        india_city=lead.india_city,
        trigger_id=lead.trigger_id,
        trigger_summary=lead.trigger_summary,
        event_date=lead.event_date,
        trigger_source_url=lead.trigger_source_url,
        evidence_excerpt=clean_excerpt,
        contact_id=lead.contact_id,
        contact_name=lead.contact_name,
        contact_title=lead.contact_title,
        contact_confidence=lead.contact_confidence,
        contact_source_url=lead.contact_source_url,
        recipient_mode=recipient_mode,
        salutation_target=salutation_target,
        why_now_hypothesis=clean_why_now,
        channel=channel,
        draft_type=draft_type,
        evidence_items=evidence_items,
        approved_capabilities=approved_caps,
        parent_draft_id=parent_draft_id,
        parent_subject=parent_subject,
        parent_body=parent_body,
        context_hash=context_hash,
    )


def _extract_clean_excerpt(verify_notes: str | None) -> str:
    if not verify_notes:
        return ""
    try:
        parsed = json.loads(verify_notes)
        if isinstance(parsed, dict):
            return str(parsed.get("evidence_excerpt") or "")[:500]
    except json.JSONDecodeError:
        pass
    return ""


def _sanitize_untrusted_text(text: str) -> str:
    return " ".join(_INJECTION_CLEAN_RE.sub("[filtered]", text).split())
