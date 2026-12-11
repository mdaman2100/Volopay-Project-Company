"""Phase 3 deterministic independent source verification engine."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from app.config import CITY_ALIASES, Settings, normalize_city
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.logging_config import get_logger
from app.schemas import VerificationStatus
from app.services.deduplication import (
    DeduplicationResult,
    detect_duplicates_and_conflicts,
    source_authority_rank,
)
from app.services.evidence_extractor import (
    ExtractedEvidence,
    check_company_in_evidence,
    check_quote_supported,
    extract_evidence,
)
from app.services.query_builder import calculate_date_window
from app.services.source_fetcher import FetchResult, SourceFetcher

logger = get_logger(__name__)

_SUMMARY_STOPWORDS = frozenset(
    {"a", "an", "and", "at", "by", "for", "from", "in", "into", "its", "new", "of", "on", "or", "the", "to", "with"}
)
_SSRF_REJECT_CODES = frozenset(
    {
        "ssrf_blocked",
        "unsupported_scheme",
        "unsafe_port",
        "embedded_credentials",
        "invalid_url",
        "invalid_port",
        "dns_rebinding_detected",
    }
)


@dataclass
class VerificationCounts:
    """Summary counts for a verification run."""

    eligible: int = 0
    processed: int = 0
    verified: int = 0
    rejected: int = 0
    needs_review: int = 0
    duplicate: int = 0
    failed: int = 0


@dataclass
class TriggerVerificationOutcome:
    """Detailed verification result for a single trigger."""

    trigger_id: int
    run_id: int
    company_name: str
    company_domain: str
    source_url: str
    previous_status: str
    new_status: str
    reason_codes: list[str]
    notes_summary: str
    is_duplicate: bool = False


@dataclass
class VerificationRunSummary:
    """Complete result returned by Phase 3 verification (dry-run or live)."""

    status: str
    counts: VerificationCounts
    elapsed_seconds: float
    outcomes: list[TriggerVerificationOutcome] = field(default_factory=list)
    error_message: str | None = None


def run_verification(
    settings: Settings,
    *,
    run_id: int | None = None,
    limit: int | None = None,
    force: bool = False,
    dry_run: bool = False,
    fetcher: SourceFetcher | None = None,
) -> VerificationRunSummary:
    """Verify pending/reviewable triggers against their public source URLs."""
    started = time.monotonic()
    counts = VerificationCounts()
    outcomes: list[TriggerVerificationOutcome] = []

    if limit is not None and limit <= 0:
        raise ValueError("limit must be positive")

    if not settings.database_path.is_file():
        return VerificationRunSummary(
            status="dry_run" if dry_run else "empty",
            counts=counts,
            elapsed_seconds=round(time.monotonic() - started, 3),
        )

    if not dry_run:
        init_db(settings.database_path)

    with connection_context(settings.database_path) as conn:
        eligible_rows = _load_eligible_triggers(
            conn, run_id=run_id, limit=limit, force=force
        )
        counts.eligible = len(eligible_rows)

        if dry_run or not eligible_rows:
            for row in eligible_rows:
                outcomes.append(
                    TriggerVerificationOutcome(
                        trigger_id=int(row["id"]),
                        run_id=int(row["run_id"]),
                        company_name=str(row["company_name"]),
                        company_domain=str(row["company_domain"]),
                        source_url=str(row["source_url"]),
                        previous_status=str(row["verification_status"]),
                        new_status=str(row["verification_status"]),
                        reason_codes=["eligible_for_verification"],
                        notes_summary="Dry-run only; no network fetch executed",
                    )
                )
            return VerificationRunSummary(
                status="dry_run" if dry_run else "empty",
                counts=counts,
                elapsed_seconds=round(time.monotonic() - started, 3),
                outcomes=outcomes,
            )

        active_fetcher = fetcher or SourceFetcher(settings)
        affected_run_ids: set[int] = set()

        for row in eligible_rows:
            trigger_id = int(row["id"])
            trig_run_id = int(row["run_id"])
            affected_run_ids.add(trig_run_id)
            try:
                outcome = _verify_single_trigger(
                    conn=conn,
                    row=row,
                    settings=settings,
                    fetcher=active_fetcher,
                )
                outcomes.append(outcome)
                counts.processed += 1
                if outcome.new_status == VerificationStatus.VERIFIED.value:
                    counts.verified += 1
                elif outcome.new_status == VerificationStatus.REJECTED.value:
                    counts.rejected += 1
                elif outcome.new_status == VerificationStatus.NEEDS_REVIEW.value:
                    counts.needs_review += 1
                if outcome.is_duplicate:
                    counts.duplicate += 1
            except Exception as exc:
                counts.failed += 1
                logger.error(
                    "Unexpected error verifying trigger %s: %s",
                    trigger_id,
                    type(exc).__name__,
                    extra={"stage": "verification"},
                )

        for affected_id in sorted(affected_run_ids):
            _sync_run_verification_counts(conn, affected_id)

    final_status = "completed"
    if counts.failed > 0:
        final_status = "partial" if counts.processed > 0 else "failed"

    return VerificationRunSummary(
        status=final_status,
        counts=counts,
        elapsed_seconds=round(time.monotonic() - started, 3),
        outcomes=outcomes,
    )


def _load_eligible_triggers(
    conn: sqlite3.Connection,
    *,
    run_id: int | None,
    limit: int | None,
    force: bool,
) -> list[sqlite3.Row]:
    # Check table exists cleanly for dry-run on empty DBs
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'triggers';"
    ).fetchone()
    if has_table is None:
        return []

    clauses: list[str] = []
    params: list[Any] = []
    if not force:
        clauses.append("t.verification_status IN ('pending', 'needs_review')")
    if run_id is not None:
        clauses.append("t.run_id = ?")
        params.append(run_id)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    limit_sql = "LIMIT ?" if limit is not None else ""
    if limit is not None:
        params.append(limit)

    sql = f"""
        SELECT
            t.id,
            t.company_id,
            t.run_id,
            t.trigger_type,
            t.summary,
            t.event_date,
            t.source_url,
            t.evidence_quote,
            t.verification_status,
            t.verify_notes,
            t.rejection_reason,
            c.name AS company_name,
            c.domain AS company_domain,
            c.india_city AS company_city,
            r.params_json AS run_params_json
        FROM triggers t
        JOIN companies c ON c.id = t.company_id
        JOIN runs r ON r.id = t.run_id
        {where_sql}
        ORDER BY t.id ASC
        {limit_sql};
    """
    return list(conn.execute(sql, tuple(params)).fetchall())


def _resolve_run_date_window(
    run_params_json: str | None, settings: Settings
) -> tuple[date, date]:
    if run_params_json:
        try:
            params = json.loads(run_params_json)
            dw = params.get("date_window") if isinstance(params, dict) else None
            if isinstance(dw, dict) and dw.get("start_date") and dw.get("end_date"):
                return (
                    date.fromisoformat(str(dw["start_date"])),
                    date.fromisoformat(str(dw["end_date"])),
                )
        except (json.JSONDecodeError, ValueError, TypeError):
            pass

    fallback = calculate_date_window(
        settings.window_days, timezone_name=settings.research_timezone
    )
    return fallback.start_date, fallback.end_date


def _parse_existing_provenance(verify_notes: str | None) -> dict[str, Any]:
    if not verify_notes:
        return {}
    try:
        parsed = json.loads(verify_notes)
        if isinstance(parsed, dict):
            if "discovery_provenance" in parsed and isinstance(
                parsed["discovery_provenance"], dict
            ):
                return parsed["discovery_provenance"]
            if parsed.get("phase") == "phase-2-discovery":
                return parsed
    except json.JSONDecodeError:
        pass
    return {}


def _load_sibling_triggers(
    conn: sqlite3.Connection, *, company_id: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT
            t.id, t.summary, t.event_date, t.source_url, t.verification_status, t.verify_notes,
            c.india_city
        FROM triggers t
        JOIN companies c ON c.id = t.company_id
        WHERE t.company_id = ?;
        """,
        (company_id,),
    ).fetchall()
    siblings: list[dict[str, Any]] = []
    for row in rows:
        final_url = None
        canonical_url = None
        if row["verify_notes"]:
            try:
                notes_obj = json.loads(row["verify_notes"])
                if isinstance(notes_obj, dict):
                    final_url = notes_obj.get("final_url")
                    canonical_url = notes_obj.get("canonical_url")
            except json.JSONDecodeError:
                pass
        siblings.append(
            {
                "id": int(row["id"]),
                "summary": row["summary"],
                "event_date": row["event_date"],
                "source_url": row["source_url"],
                "final_url": final_url,
                "canonical_url": canonical_url,
                "verification_status": row["verification_status"],
                "india_city": _extract_city_from_text(str(row["summary"] or "")) or row["india_city"],
            }
        )
    return siblings


def _verify_single_trigger(
    *,
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    settings: Settings,
    fetcher: SourceFetcher,
) -> TriggerVerificationOutcome:
    trigger_id = int(row["id"])
    company_id = int(row["company_id"])
    trig_run_id = int(row["run_id"])
    company_name = str(row["company_name"])
    company_domain = str(row["company_domain"])
    company_city = row["company_city"]
    source_url = str(row["source_url"])
    previous_status = str(row["verification_status"])
    candidate_summary = str(row["summary"])
    candidate_quote = str(row["evidence_quote"])
    candidate_date = (
        date.fromisoformat(str(row["event_date"])) if row["event_date"] else None
    )

    discovery_prov = _parse_existing_provenance(row["verify_notes"])
    parent_company = (
        str(discovery_prov["parent_company"])
        if discovery_prov.get("parent_company")
        else None
    )
    phase2_flags = discovery_prov.get("review_flags") or []
    win_start, win_end = _resolve_run_date_window(row["run_params_json"], settings)

    # Check A: Secure HTTP fetch
    fetch_res: FetchResult = fetcher.fetch(source_url)
    reject_codes: list[str] = []
    review_codes: list[str] = []
    checks: dict[str, dict[str, Any]] = {}

    if not fetch_res.ok:
        if fetch_res.reason_code in _SSRF_REJECT_CODES:
            reject_codes.append(fetch_res.reason_code)
            checks["A_source_accessibility"] = {
                "status": "fail_reject",
                "reason": fetch_res.reason_code,
                "detail": fetch_res.error_message,
            }
        else:
            review_codes.append(fetch_res.reason_code)
            checks["A_source_accessibility"] = {
                "status": "needs_review",
                "reason": fetch_res.reason_code,
                "http_status": fetch_res.status_code,
                "detail": fetch_res.error_message,
            }

        evidence = ExtractedEvidence()
        dedup = DeduplicationResult()
    else:
        checks["A_source_accessibility"] = {
            "status": "pass",
            "http_status": fetch_res.status_code,
            "final_url": fetch_res.final_url,
            "from_cache": fetch_res.from_cache,
        }
        evidence = extract_evidence(
            fetch_res.html_or_text,
            base_url=fetch_res.final_url or source_url,
            content_type=fetch_res.content_type,
        )

        # Check B: Company identity
        comp_status, comp_reason = check_company_in_evidence(
            company_name=company_name,
            company_domain=company_domain,
            parent_company=parent_company,
            evidence=evidence,
        )
        if comp_status == "absent":
            reject_codes.append(comp_reason)
        elif comp_status == "ambiguous" or "ambiguous_parent_subsidiary" in phase2_flags:
            review_codes.append(
                "parent_subsidiary_ambiguous"
                if "ambiguous_parent_subsidiary" in phase2_flags
                else comp_reason
            )
        checks["B_company_identity"] = {
            "status": comp_status,
            "reason": comp_reason,
            "parent_company": parent_company,
        }

        # Check C: India-specific location
        if not evidence.india_locations_found:
            loc_code = (
                "non_india_event"
                if evidence.non_india_locations_found
                else "no_india_location_evidence"
            )
            reject_codes.append(loc_code)
            checks["C_india_location"] = {
                "status": "fail_reject",
                "reason": loc_code,
                "non_india_locations": evidence.non_india_locations_found,
            }
        else:
            specific_cities = [loc for loc in evidence.india_locations_found if loc != "India"]
            trigger_city = _extract_city_from_text(f"{candidate_summary} {candidate_quote}")
            cand_city_norm = trigger_city or normalize_city(str(company_city or ""))
            if cand_city_norm and specific_cities and cand_city_norm not in specific_cities:
                review_codes.append("conflicting_india_city")
                checks["C_india_location"] = {
                    "status": "needs_review",
                    "reason": "conflicting_india_city",
                    "candidate_city": cand_city_norm,
                    "source_cities": specific_cities,
                }
            else:
                checks["C_india_location"] = {
                    "status": "pass",
                    "locations": evidence.india_locations_found,
                }

        # Check D: Genuine GCC establishment or expansion
        if evidence.has_unrelated_expansion_only:
            reject_codes.append("unrelated_non_gcc_event")
            checks["D_gcc_trigger"] = {
                "status": "fail_reject",
                "reason": "unrelated_non_gcc_event",
            }
        elif not evidence.has_gcc_context:
            review_codes.append("uncertain_gcc_trigger")
            checks["D_gcc_trigger"] = {
                "status": "needs_review",
                "reason": "uncertain_gcc_trigger",
            }
        else:
            checks["D_gcc_trigger"] = {"status": "pass"}

        # Check E: Event date within inclusive window [win_start, win_end]
        check_e = _evaluate_date_check(
            candidate_date=candidate_date,
            evidence=evidence,
            win_start=win_start,
            win_end=win_end,
            reject_codes=reject_codes,
            review_codes=review_codes,
        )
        checks["E_event_date_window"] = check_e

        # Check F: Evidence quote supported by source text
        quote_status, quote_reason = check_quote_supported(candidate_quote, evidence)
        if quote_status == "unsupported":
            review_codes.append(quote_reason)
        checks["F_evidence_quote"] = {
            "status": quote_status,
            "reason": quote_reason,
        }

        # Check G: Consistency between source evidence and candidate summary
        summary_overlap = _summary_overlap_ratio(
            candidate_summary, f"{evidence.title} {evidence.cleaned_excerpt}"
        )
        if summary_overlap == 0.0:
            reject_codes.append("summary_contradicts_source")
            checks["G_summary_consistency"] = {
                "status": "fail_reject",
                "overlap": summary_overlap,
            }
        elif summary_overlap < 0.35:
            review_codes.append("summary_mismatch_or_uncertain")
            checks["G_summary_consistency"] = {
                "status": "needs_review",
                "overlap": round(summary_overlap, 3),
            }
        else:
            checks["G_summary_consistency"] = {
                "status": "pass",
                "overlap": round(summary_overlap, 3),
            }

        # Deduplication & conflict detection
        siblings = _load_sibling_triggers(conn, company_id=company_id)
        trigger_city_for_dedup = (
            _extract_city_from_text(f"{candidate_summary} {candidate_quote}") or company_city
        )
        dedup = detect_duplicates_and_conflicts(
            trigger_id=trigger_id,
            company_domain=company_domain,
            india_city=trigger_city_for_dedup,
            summary=candidate_summary,
            event_date=candidate_date,
            source_url=source_url,
            final_url=fetch_res.final_url,
            canonical_url=evidence.canonical_url,
            sibling_triggers=siblings,
        )
        if dedup.conflict_codes:
            review_codes.extend(dedup.conflict_codes)
        if dedup.is_duplicate:
            review_codes.append(dedup.duplicate_kind or "duplicate_event")

    # Determine final verification status (never promote uncertain evidence)
    if reject_codes:
        new_status = VerificationStatus.REJECTED
    elif review_codes:
        new_status = VerificationStatus.NEEDS_REVIEW
    else:
        new_status = VerificationStatus.VERIFIED

    all_reasons = list(dict.fromkeys(reject_codes + review_codes))
    authority_score, authority_label = source_authority_rank(
        fetch_res.final_url or source_url, company_domain
    )

    notes_payload = {
        "phase": "phase-3-verification",
        "discovery_provenance": discovery_prov,
        "final_url": fetch_res.final_url,
        "canonical_url": evidence.canonical_url,
        "redirect_chain": fetch_res.redirect_chain,
        "source_authority": {"score": authority_score, "type": authority_label},
        "window": {"start": win_start.isoformat(), "end": win_end.isoformat()},
        "dates": {
            "candidate_event_date": candidate_date.isoformat() if candidate_date else None,
            "extracted_event_dates": [d.isoformat() for d in evidence.event_dates],
            "publication_date": (
                evidence.publication_date.isoformat() if evidence.publication_date else None
            ),
            "modification_date": (
                evidence.modification_date.isoformat() if evidence.modification_date else None
            ),
            "stale_years": evidence.stale_years_in_event_context,
        },
        "checks": checks,
        "reason_codes": all_reasons,
        "prompt_injection_detected": evidence.prompt_injection_detected,
        "deduplication": {
            "is_duplicate": dedup.is_duplicate,
            "duplicate_kind": dedup.duplicate_kind,
            "duplicate_of_trigger_id": dedup.duplicate_of_trigger_id,
            "preferred_source": dedup.preferred_source,
            "alternative_urls": dedup.alternative_urls,
            "notes": dedup.notes,
        },
        "evidence_excerpt": evidence.cleaned_excerpt[:600],
    }

    concise_reason = "; ".join(all_reasons) if all_reasons else None
    checked_at = utc_now_iso()

    with transaction(conn):
        conn.execute(
            """
            UPDATE triggers
            SET verification_status = ?,
                verify_notes = ?,
                rejection_reason = ?,
                checked_at = ?
            WHERE id = ?;
            """,
            (
                new_status.value,
                json.dumps(notes_payload, ensure_ascii=False),
                concise_reason if new_status != VerificationStatus.VERIFIED else None,
                checked_at,
                trigger_id,
            ),
        )
        action = f"trigger_{new_status.value}"
        conn.execute(
            """
            INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
            VALUES (?, 'trigger', ?, 'verification', ?, ?, ?);
            """,
            (
                trig_run_id,
                trigger_id,
                action,
                json.dumps(
                    {
                        "previous_status": previous_status,
                        "new_status": new_status.value,
                        "reason_codes": all_reasons,
                        "source_url": source_url,
                        "final_url": fetch_res.final_url,
                    }
                ),
                checked_at,
            ),
        )
        if dedup.is_duplicate and dedup.duplicate_of_trigger_id is not None:
            conn.execute(
                """
                INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
                VALUES (?, 'trigger', ?, 'verification', 'trigger_duplicate_detected', ?, ?);
                """,
                (
                    trig_run_id,
                    trigger_id,
                    json.dumps(
                        {
                            "duplicate_kind": dedup.duplicate_kind,
                            "duplicate_of_trigger_id": dedup.duplicate_of_trigger_id,
                            "alternative_urls": dedup.alternative_urls,
                            "preferred_source": dedup.preferred_source,
                        }
                    ),
                    checked_at,
                ),
            )

    notes_summary = (
        f"Checks passed ({authority_label})"
        if not all_reasons
        else f"Flags: {', '.join(all_reasons)}"
    )
    return TriggerVerificationOutcome(
        trigger_id=trigger_id,
        run_id=trig_run_id,
        company_name=company_name,
        company_domain=company_domain,
        source_url=source_url,
        previous_status=previous_status,
        new_status=new_status.value,
        reason_codes=all_reasons or ["all_checks_passed"],
        notes_summary=notes_summary,
        is_duplicate=dedup.is_duplicate,
    )


def _evaluate_date_check(
    *,
    candidate_date: date | None,
    evidence: ExtractedEvidence,
    win_start: date,
    win_end: date,
    reject_codes: list[str],
    review_codes: list[str],
) -> dict[str, Any]:
    extracted = evidence.event_dates
    stale_years = [yr for yr in evidence.stale_years_in_event_context if yr < win_start.year]

    # Recently published/updated article discussing a stale historical event
    if stale_years and not any(win_start <= d <= win_end for d in extracted):
        reject_codes.append("stale_event_in_recent_article")
        return {
            "status": "fail_reject",
            "reason": "stale_event_in_recent_article",
            "stale_years": stale_years,
        }

    # Explicit out-of-window extracted event dates with no in-window event dates
    if extracted and all(d < win_start or d > win_end for d in extracted):
        reject_codes.append("event_outside_window")
        return {
            "status": "fail_reject",
            "reason": "event_outside_window",
            "extracted_event_dates": [d.isoformat() for d in extracted],
        }

    if candidate_date is not None:
        if candidate_date < win_start or candidate_date > win_end:
            reject_codes.append("event_outside_window")
            return {
                "status": "fail_reject",
                "reason": "event_outside_window",
                "candidate_event_date": candidate_date.isoformat(),
            }
        # Conflicting dates in source text
        if len(extracted) > 1 and (max(extracted) - min(extracted)).days > 3:
            review_codes.append("conflicting_event_dates")
            return {
                "status": "needs_review",
                "reason": "conflicting_event_dates",
                "extracted_event_dates": [d.isoformat() for d in extracted],
            }
        if extracted and all(abs((d - candidate_date).days) > 2 for d in extracted):
            review_codes.append("conflicting_event_dates")
            return {
                "status": "needs_review",
                "reason": "conflicting_event_dates",
                "candidate_event_date": candidate_date.isoformat(),
                "extracted_event_dates": [d.isoformat() for d in extracted],
            }
        return {
            "status": "pass",
            "candidate_event_date": candidate_date.isoformat(),
            "extracted_event_dates": [d.isoformat() for d in extracted],
        }

    # Missing candidate event_date -> never infer missing exact dates
    review_codes.append("missing_event_date")
    return {
        "status": "needs_review",
        "reason": "missing_event_date",
        "extracted_event_dates": [d.isoformat() for d in extracted],
        "publication_date": (
            evidence.publication_date.isoformat() if evidence.publication_date else None
        ),
    }


def _extract_city_from_text(text: str) -> str | None:
    low = text.lower()
    for alias in sorted(CITY_ALIASES.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(alias)}\b", low):
            return CITY_ALIASES[alias]
    return None


def _summary_overlap_ratio(summary: str, source_text: str) -> float:
    s_tokens = {
        tok
        for tok in re.findall(r"[a-z0-9]+", summary.lower())
        if len(tok) > 2 and tok not in _SUMMARY_STOPWORDS
    }
    if not s_tokens:
        return 0.0
    src_tokens = set(re.findall(r"[a-z0-9]+", source_text.lower()))
    return len(s_tokens & src_tokens) / len(s_tokens)


def _sync_run_verification_counts(conn: sqlite3.Connection, run_id: int) -> None:
    row = conn.execute(
        """
        SELECT
            SUM(CASE WHEN verification_status = 'verified' THEN 1 ELSE 0 END) AS verified_cnt,
            SUM(CASE WHEN verification_status = 'rejected' THEN 1 ELSE 0 END) AS rejected_cnt
        FROM triggers
        WHERE run_id = ?;
        """,
        (run_id,),
    ).fetchone()
    verified_cnt = int(row["verified_cnt"] or 0) if row else 0
    rejected_cnt = int(row["rejected_cnt"] or 0) if row else 0
    with transaction(conn):
        conn.execute(
            "UPDATE runs SET verified = ?, rejected = ? WHERE id = ?;",
            (verified_cnt, rejected_cnt, run_id),
        )
