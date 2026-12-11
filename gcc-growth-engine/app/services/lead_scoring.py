"""Deterministic, explainable Phase 4 lead scoring and ranking engine."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from app.config import Settings, resolve_timezone
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.services.contact_verification import PLACEHOLDER_TITLE, confidence_rank
from app.services.why_now import WhyNowResult, generate_why_now

SCORING_RULE_VERSION = "v1.0"

_HEADCOUNT_SIGNAL_RE = re.compile(
    r"\b\d[\d,]*\+?\s*(?:engineers?|employees?|staff|people|specialists?|roles?|jobs?|seats?|professionals?|tech\s+talent)\b",
    re.IGNORECASE,
)
_INVESTMENT_SIGNAL_RE = re.compile(
    r"(?:(?:\$|usd|inr|rs\.?|rupees?|€|eur|£)\s*\d[\d,.]*(?:\s*(?:million|billion|mn|bn|m|b|crore|cr|lakh))?\b|"
    r"\b\d[\d,.]*\s*(?:million|billion|crore|cr)\s*(?:dollars?|usd|inr|rupees?|investment|funding|capex)?\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ScoreBreakdown:
    """Transparent component breakdown for a company's lead score."""

    recency_points: int
    recency_bucket: str
    verified_city_points: int
    contact_confidence_points: int
    scale_signal_points: int
    event_age_days: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "recency_points": self.recency_points,
            "recency_bucket": self.recency_bucket,
            "verified_city_points": self.verified_city_points,
            "contact_confidence_points": self.contact_confidence_points,
            "scale_signal_points": self.scale_signal_points,
            "event_age_days": self.event_age_days,
            "total": (
                self.recency_points
                + self.verified_city_points
                + self.contact_confidence_points
                + self.scale_signal_points
            ),
        }


@dataclass
class LeadScoreEvaluation:
    """Pure scoring evaluation result for a single trigger/contact pair."""

    eligible: bool
    ineligible_reason: str | None = None
    total_score: int = 0
    priority: str = "Low"
    breakdown: ScoreBreakdown | None = None
    has_verified_scale_signal: bool = False
    verified_city: str | None = None


@dataclass
class RankedCompanyLead:
    """Scored and ranked qualified company ready for Phase 5 outreach."""

    rank: int
    company_id: int
    company_name: str
    company_domain: str
    india_city: str | None
    trigger_id: int
    trigger_summary: str
    event_date: str
    trigger_source_url: str
    contact_id: int | None
    contact_name: str | None
    contact_title: str
    contact_confidence: str
    contact_source_url: str | None
    why_now: str
    why_now_pain_categories: list[str]
    total_score: int
    priority: str
    breakdown: dict[str, Any]
    event_age_days: int
    rule_version: str
    as_of_date: str


@dataclass
class ScoringRunSummary:
    """Summary returned by run_lead_scoring()."""

    status: str
    as_of_date: str
    research_timezone: str
    rule_version: str
    eligible_count: int
    ineligible_count: int
    elapsed_seconds: float
    ranked_leads: list[RankedCompanyLead] = field(default_factory=list)
    ineligible_companies: list[dict[str, Any]] = field(default_factory=list)


def has_verified_headcount_or_investment(verify_notes: str | None) -> bool:
    """Award +1 only when the independently verified source excerpt contains size/investment proof."""
    if not verify_notes:
        return False
    try:
        notes = json.loads(verify_notes)
    except json.JSONDecodeError:
        return False
    if not isinstance(notes, dict):
        return False
    excerpt = str(notes.get("evidence_excerpt") or "")
    if not excerpt:
        return False
    return bool(_HEADCOUNT_SIGNAL_RE.search(excerpt) or _INVESTMENT_SIGNAL_RE.search(excerpt))


def extract_verified_india_city(
    company_city: str | None, verify_notes: str | None
) -> str | None:
    """Return city only when Phase 3 independently confirmed India location check."""
    if not verify_notes:
        return None
    try:
        notes = json.loads(verify_notes)
    except json.JSONDecodeError:
        return None
    if not isinstance(notes, dict):
        return None
    checks = notes.get("checks")
    if not isinstance(checks, dict):
        return None
    loc_check = checks.get("C_india_location")
    if not isinstance(loc_check, dict) or loc_check.get("status") != "pass":
        return None
    locations = loc_check.get("locations") or []
    specific = [str(loc) for loc in locations if str(loc) and str(loc) != "India"]
    if company_city and company_city.strip():
        return company_city.strip()
    return specific[0] if specific else None


def score_company_lead(
    *,
    company_city: str | None,
    trigger: dict[str, Any],
    contact: dict[str, Any] | None,
    as_of_date: date,
    window_days: int = 60,
) -> LeadScoreEvaluation:
    """Pure deterministic scoring function (0-8 points) for one trigger + contact."""
    if trigger.get("verification_status") != "verified":
        return LeadScoreEvaluation(eligible=False, ineligible_reason="unverified_trigger")

    raw_date = trigger.get("event_date")
    if not raw_date:
        return LeadScoreEvaluation(eligible=False, ineligible_reason="missing_event_date")
    try:
        ev_date = raw_date if isinstance(raw_date, date) else date.fromisoformat(str(raw_date))
    except ValueError:
        return LeadScoreEvaluation(eligible=False, ineligible_reason="invalid_event_date")

    age_days = (as_of_date - ev_date).days
    if age_days < 0:
        return LeadScoreEvaluation(eligible=False, ineligible_reason="future_dated_trigger")
    if age_days > window_days:
        return LeadScoreEvaluation(eligible=False, ineligible_reason="expired_trigger")

    # Mutually exclusive recency points
    if age_days <= 14:
        recency_pts = 3
        recency_bucket = "0_14_days"
    elif age_days <= 30:
        recency_pts = 2
        recency_bucket = "15_30_days"
    else:
        recency_pts = 0
        recency_bucket = "31_plus_days_in_window"

    # Verified India city (+2)
    verify_notes = trigger.get("verify_notes")
    verified_city = extract_verified_india_city(company_city, verify_notes)
    city_pts = 2 if verified_city else 0

    # Mutually exclusive contact confidence points (+2 / +1 / +0)
    conf_pts = 0
    if contact is not None and contact.get("review_status") != "rejected":
        conf = str(contact.get("confidence") or "not_found").lower()
        if conf == "high":
            conf_pts = 2
        elif conf == "medium":
            conf_pts = 1

    # Verified headcount or investment signal (+1)
    has_scale = has_verified_headcount_or_investment(verify_notes)
    scale_pts = 1 if has_scale else 0

    total = recency_pts + city_pts + conf_pts + scale_pts
    if total >= 6:
        priority = "High"
    elif total >= 4:
        priority = "Medium"
    else:
        priority = "Low"

    breakdown = ScoreBreakdown(
        recency_points=recency_pts,
        recency_bucket=recency_bucket,
        verified_city_points=city_pts,
        contact_confidence_points=conf_pts,
        scale_signal_points=scale_pts,
        event_age_days=age_days,
    )
    return LeadScoreEvaluation(
        eligible=True,
        total_score=total,
        priority=priority,
        breakdown=breakdown,
        has_verified_scale_signal=has_scale,
        verified_city=verified_city,
    )


def run_lead_scoring(
    settings: Settings,
    *,
    limit: int | None = None,
    as_of_date: date | None = None,
    dry_run: bool = False,
) -> ScoringRunSummary:
    """Compute, persist, and rank qualified GCC leads deterministically without Claude."""
    started = time.monotonic()
    if limit is not None and limit <= 0:
        raise ValueError("limit must be positive")

    effective_date = (
        as_of_date or datetime.now(resolve_timezone(settings.research_timezone)).date()
    )

    if not settings.database_path.is_file():
        return ScoringRunSummary(
            status="dry_run" if dry_run else "empty",
            as_of_date=effective_date.isoformat(),
            research_timezone=settings.research_timezone,
            rule_version=SCORING_RULE_VERSION,
            eligible_count=0,
            ineligible_count=0,
            elapsed_seconds=round(time.monotonic() - started, 3),
        )

    if not dry_run:
        init_db(settings.database_path)

    with connection_context(settings.database_path) as conn:
        has_companies = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'companies';"
        ).fetchone()
        if has_companies is None:
            return ScoringRunSummary(
                status="dry_run" if dry_run else "empty",
                as_of_date=effective_date.isoformat(),
                research_timezone=settings.research_timezone,
                rule_version=SCORING_RULE_VERSION,
                eligible_count=0,
                ineligible_count=0,
                elapsed_seconds=round(time.monotonic() - started, 3),
            )

        companies = conn.execute(
            "SELECT id, name, domain, hq_country, india_city FROM companies ORDER BY id ASC;"
        ).fetchall()
        if not companies:
            return ScoringRunSummary(
                status="dry_run" if dry_run else "empty",
                as_of_date=effective_date.isoformat(),
                research_timezone=settings.research_timezone,
                rule_version=SCORING_RULE_VERSION,
                eligible_count=0,
                ineligible_count=0,
                elapsed_seconds=round(time.monotonic() - started, 3),
            )

        candidates: list[tuple[RankedCompanyLead, WhyNowResult]] = []
        ineligible: list[dict[str, Any]] = []

        for comp in companies:
            cid = int(comp["id"])
            triggers = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, run_id, trigger_type, summary, event_date, source_url,
                           verification_status, verify_notes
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

            best_eval: LeadScoreEvaluation | None = None
            best_trigger: dict[str, Any] | None = None
            rejection_reasons: list[str] = []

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
                        rejection_reasons.append(ev.ineligible_reason)
                    continue
                if best_eval is None or _is_better_eval(ev, trig, best_eval, best_trigger):
                    best_eval = ev
                    best_trigger = trig

            if best_eval is None or best_trigger is None or best_eval.breakdown is None:
                reason = rejection_reasons[0] if rejection_reasons else "no_triggers"
                ineligible.append(
                    {
                        "company_id": cid,
                        "company_name": str(comp["name"]),
                        "company_domain": str(comp["domain"]),
                        "reason": reason,
                    }
                )
                if not dry_run:
                    _mark_company_ineligible(conn, cid)
                continue

            why_now_res = generate_why_now(
                company_name=str(comp["name"]),
                india_city=best_eval.verified_city or comp["india_city"],
                hq_country=comp["hq_country"],
                trigger_id=int(best_trigger["id"]),
                trigger_type=str(best_trigger["trigger_type"]),
                trigger_summary=str(best_trigger["summary"]),
                event_date=str(best_trigger["event_date"]),
                trigger_source_url=str(best_trigger["source_url"]),
                has_size_or_investment_signal=best_eval.has_verified_scale_signal,
            )

            lead = RankedCompanyLead(
                rank=0,
                company_id=cid,
                company_name=str(comp["name"]),
                company_domain=str(comp["domain"]),
                india_city=best_eval.verified_city or comp["india_city"],
                trigger_id=int(best_trigger["id"]),
                trigger_summary=str(best_trigger["summary"]),
                event_date=str(best_trigger["event_date"]),
                trigger_source_url=str(best_trigger["source_url"]),
                contact_id=int(contact["id"]) if contact else None,
                contact_name=contact["full_name"] if contact else None,
                contact_title=str(contact["title"]) if contact else PLACEHOLDER_TITLE,
                contact_confidence=str(contact["confidence"]) if contact else "not_found",
                contact_source_url=contact["source_url"] if contact else None,
                why_now=why_now_res.sentence,
                why_now_pain_categories=why_now_res.pain_categories,
                total_score=best_eval.total_score,
                priority=best_eval.priority,
                breakdown=best_eval.breakdown.to_dict(),
                event_age_days=best_eval.breakdown.event_age_days,
                rule_version=SCORING_RULE_VERSION,
                as_of_date=effective_date.isoformat(),
            )
            candidates.append((lead, why_now_res))

        # Rank by score DESC, contact confidence DESC, trigger recency ASC, stable company_id ASC
        candidates.sort(
            key=lambda pair: (
                -pair[0].total_score,
                -confidence_rank(pair[0].contact_confidence),
                pair[0].event_age_days,
                pair[0].company_id,
            )
        )

        if not dry_run:
            now_utc = utc_now_iso()
            for lead, why_now_res in candidates:
                _persist_company_score(
                    conn=conn,
                    lead=lead,
                    why_now_res=why_now_res,
                    research_timezone=settings.research_timezone,
                    scored_at=now_utc,
                )

        ranked_leads = [pair[0] for pair in candidates]
        if limit is not None:
            ranked_leads = ranked_leads[:limit]
        for idx, lead in enumerate(ranked_leads, start=1):
            lead.rank = idx

    return ScoringRunSummary(
        status="dry_run" if dry_run else "completed",
        as_of_date=effective_date.isoformat(),
        research_timezone=settings.research_timezone,
        rule_version=SCORING_RULE_VERSION,
        eligible_count=len(candidates),
        ineligible_count=len(ineligible),
        elapsed_seconds=round(time.monotonic() - started, 3),
        ranked_leads=ranked_leads,
        ineligible_companies=ineligible,
    )


def _is_better_eval(
    cand_eval: LeadScoreEvaluation,
    cand_trig: dict[str, Any],
    best_eval: LeadScoreEvaluation,
    best_trig: dict[str, Any] | None,
) -> bool:
    assert cand_eval.breakdown is not None and best_eval.breakdown is not None
    assert best_trig is not None
    cand_key = (
        cand_eval.total_score,
        -cand_eval.breakdown.event_age_days,
        -int(cand_trig["id"]),
    )
    best_key = (
        best_eval.total_score,
        -best_eval.breakdown.event_age_days,
        -int(best_trig["id"]),
    )
    return cand_key > best_key


def _mark_company_ineligible(conn: sqlite3.Connection, company_id: int) -> None:
    with transaction(conn):
        conn.execute(
            "UPDATE companies SET score = 0.0, updated_at = ? WHERE id = ?;",
            (utc_now_iso(), company_id),
        )
        conn.execute("DELETE FROM company_scores WHERE company_id = ?;", (company_id,))


def _persist_company_score(
    *,
    conn: sqlite3.Connection,
    lead: RankedCompanyLead,
    why_now_res: WhyNowResult,
    research_timezone: str,
    scored_at: str,
) -> None:
    why_now_payload = {
        "sentence": why_now_res.sentence,
        "pain_categories": why_now_res.pain_categories,
        "trigger_id": why_now_res.trigger_id,
        "trigger_source_url": why_now_res.trigger_source_url,
        "verified_facts_used": why_now_res.verified_facts_used,
    }
    with transaction(conn):
        conn.execute(
            """
            UPDATE companies
            SET score = ?, why_now = ?, updated_at = ?
            WHERE id = ?;
            """,
            (float(lead.total_score), lead.why_now, scored_at, lead.company_id),
        )
        conn.execute(
            """
            INSERT INTO company_scores (
                company_id, total_score, priority, score_breakdown_json,
                selected_trigger_id, selected_contact_id, why_now_json,
                rule_version, as_of_date, research_timezone, scored_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(company_id) DO UPDATE SET
                total_score = excluded.total_score,
                priority = excluded.priority,
                score_breakdown_json = excluded.score_breakdown_json,
                selected_trigger_id = excluded.selected_trigger_id,
                selected_contact_id = excluded.selected_contact_id,
                why_now_json = excluded.why_now_json,
                rule_version = excluded.rule_version,
                as_of_date = excluded.as_of_date,
                research_timezone = excluded.research_timezone,
                scored_at = excluded.scored_at;
            """,
            (
                lead.company_id,
                lead.total_score,
                lead.priority,
                json.dumps(lead.breakdown),
                lead.trigger_id,
                lead.contact_id,
                json.dumps(why_now_payload),
                lead.rule_version,
                lead.as_of_date,
                research_timezone,
                scored_at,
            ),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
            VALUES (NULL, 'company', ?, 'scoring', 'company_scored', ?, ?);
            """,
            (
                lead.company_id,
                json.dumps(
                    {
                        "total_score": lead.total_score,
                        "priority": lead.priority,
                        "breakdown": lead.breakdown,
                        "rule_version": lead.rule_version,
                        "as_of_date": lead.as_of_date,
                    }
                ),
                scored_at,
            ),
        )
