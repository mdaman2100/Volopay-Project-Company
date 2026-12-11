"""Phase 4 Claude-powered finance contact discovery and bounded persistence."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.config import BASE_DIR, Settings
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.logging_config import get_logger
from app.schemas import ContactCandidateInput, ContactConfidence, RunConfig
from app.services.claude_client import (
    AnthropicDiscoveryClient,
    ClaudeClientError,
    normalize_url_for_matching,
)
from app.services.contact_verification import (
    VerifiedContactResult,
    confidence_rank,
    make_not_found_contact,
    verify_contact_candidate,
)
from app.services.deduplication import canonicalize_url
from app.services.source_fetcher import SourceFetcher
from app.services.usage_tracker import BudgetExhaustedError, UsageTracker

logger = get_logger(__name__)

CONTACT_PROMPT_PATH = BASE_DIR / "prompts" / "contact-discovery.md"
RAW_CONTACT_DIR = BASE_DIR / "data" / "raw" / "contacts"

CONTACT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "contacts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "full_name": {"type": ["string", "null"]},
                    "title": {"type": "string"},
                    "employer": {"type": ["string", "null"]},
                    "role_scope": {"type": ["string", "null"]},
                    "profile_url": {"type": ["string", "null"]},
                    "source_url": {"type": ["string", "null"]},
                    "evidence_quote": {"type": "string"},
                    "evidence_date": {"type": ["string", "null"]},
                    "confidence": {
                        "type": "string",
                        "enum": ["high", "medium", "low", "not_found"],
                    },
                    "confidence_reason": {"type": "string"},
                },
                "required": [
                    "full_name",
                    "title",
                    "source_url",
                    "confidence",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["contacts"],
    "additionalProperties": False,
}


@dataclass
class ContactDiscoveryCounts:
    """Explicit counts across a contact discovery run."""

    eligible_companies: int = 0
    processed_companies: int = 0
    reused_recent: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0
    not_found: int = 0
    rejected_candidates: int = 0
    failed_companies: int = 0


@dataclass
class ContactOutcomeItem:
    """Summary of selected contact outcome for a company."""

    company_id: int
    company_name: str
    company_domain: str
    contact_id: int | None
    full_name: str | None
    title: str
    confidence: str
    review_status: str
    source_url: str | None
    reused_cached: bool = False
    reason_codes: list[str] = field(default_factory=list)


@dataclass
class ContactDiscoverySummary:
    """Complete result returned by Phase 4 contact discovery."""

    status: str
    counts: ContactDiscoveryCounts
    usage: UsageTracker
    elapsed_seconds: float
    outcomes: list[ContactOutcomeItem] = field(default_factory=list)
    error_message: str | None = None


def parse_contact_payload(raw_text: str) -> tuple[list[Any], str | None]:
    """Safely parse AI JSON response into a list of contact items."""
    text = raw_text.strip()
    if not text:
        return [], "Empty model response"

    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
            except json.JSONDecodeError as exc:
                return [], f"Malformed JSON output: {exc.msg}"
        else:
            return [], "Malformed JSON output: no JSON object found"

    if isinstance(parsed, dict):
        items = parsed.get("contacts")
        if not isinstance(items, list):
            return [], "JSON object missing 'contacts' list"
        return items, None
    if isinstance(parsed, list):
        return parsed, None
    return [], "JSON payload must contain 'contacts' list"


def render_contact_prompt(
    *,
    company_name: str,
    company_domain: str,
    parent_company: str | None,
    india_city: str | None,
    trigger_summary: str,
    prompt_path: Path | None = None,
) -> tuple[str, str]:
    """Render prompts/contact-discovery.md for one verified company."""
    template = (prompt_path or CONTACT_PROMPT_PATH).read_text(encoding="utf-8")
    rendered = (
        template.replace("{{COMPANY_NAME}}", company_name)
        .replace("{{COMPANY_DOMAIN}}", company_domain)
        .replace("{{PARENT_COMPANY}}", parent_company or "None documented")
        .replace("{{INDIA_CITY}}", india_city or "India")
        .replace("{{TRIGGER_SUMMARY}}", trigger_summary)
    )
    system_prompt = (
        "You are an evidence-first B2B finance contact researcher. Use web_search to find "
        "current India/GCC finance leaders, never fabricate names or URLs, never collect private "
        "emails/phones, and return strict JSON."
    )
    return system_prompt, rendered


def run_contact_discovery(
    settings: Settings,
    *,
    run_id: int | None = None,
    company_id: int | None = None,
    limit: int | None = None,
    force: bool = False,
    dry_run: bool = False,
    client: AnthropicDiscoveryClient | None = None,
    fetcher: SourceFetcher | None = None,
    require_citation_grounding: bool = True,
    raw_dir: Path | None = None,
) -> ContactDiscoverySummary:
    """Discover and independently verify finance decision-makers for verified GCC companies."""
    started = time.monotonic()
    counts = ContactDiscoveryCounts()
    outcomes: list[ContactOutcomeItem] = []

    if limit is not None and limit <= 0:
        raise ValueError("limit must be positive")

    run_cfg = RunConfig(
        window_days=settings.window_days,
        max_companies=settings.max_companies,
        max_candidates=settings.max_candidates,
        max_web_searches=settings.max_web_searches,
        max_api_requests=settings.max_api_requests,
        max_output_tokens=settings.max_output_tokens,
        target_cities=list(settings.target_cities),
    )
    tracker = UsageTracker.from_run_config(run_cfg)

    if not settings.database_path.is_file():
        return ContactDiscoverySummary(
            status="dry_run" if dry_run else "empty",
            counts=counts,
            usage=tracker,
            elapsed_seconds=round(time.monotonic() - started, 3),
        )

    if not dry_run:
        init_db(settings.database_path)

    with connection_context(settings.database_path) as conn:
        eligible = _load_verified_companies(
            conn, run_id=run_id, company_id=company_id, limit=limit
        )
        counts.eligible_companies = len(eligible)

        if dry_run or not eligible:
            for comp in eligible:
                outcomes.append(
                    ContactOutcomeItem(
                        company_id=int(comp["company_id"]),
                        company_name=str(comp["company_name"]),
                        company_domain=str(comp["company_domain"]),
                        contact_id=None,
                        full_name=None,
                        title="Eligible (verified trigger)",
                        confidence="pending",
                        review_status="pending",
                        source_url=str(comp["trigger_source_url"]),
                        reason_codes=["eligible_verified_company"],
                    )
                )
            return ContactDiscoverySummary(
                status="dry_run" if dry_run else "empty",
                counts=counts,
                usage=tracker,
                elapsed_seconds=round(time.monotonic() - started, 3),
                outcomes=outcomes,
            )

        # Require AI credentials only when at least one company needs live contact lookup
        needs_search_companies = [
            comp
            for comp in eligible
            if force or _get_recent_contact(conn, int(comp["company_id"]), settings.contact_recency_days) is None
        ]
        ai_client: AnthropicDiscoveryClient | None = None
        if needs_search_companies:
            settings.require_ai_credentials()
            ai_client = client or AnthropicDiscoveryClient(settings)

        active_fetcher = fetcher or SourceFetcher(settings)
        archive_base = raw_dir or RAW_CONTACT_DIR
        archive_base.mkdir(parents=True, exist_ok=True)
        halted_error: str | None = None

        for comp in eligible:
            cid = int(comp["company_id"])
            cname = str(comp["company_name"])
            cdomain = str(comp["company_domain"])
            c_city = comp["india_city"]
            trig_summary = str(comp["trigger_summary"])
            parent_co = _extract_parent_company(comp["verify_notes"])

            if not force:
                cached_contact = _get_recent_contact(
                    conn, cid, settings.contact_recency_days
                )
                if cached_contact is not None:
                    counts.processed_companies += 1
                    counts.reused_recent += 1
                    _increment_conf_count(counts, str(cached_contact["confidence"]))
                    outcomes.append(
                        ContactOutcomeItem(
                            company_id=cid,
                            company_name=cname,
                            company_domain=cdomain,
                            contact_id=int(cached_contact["id"]),
                            full_name=cached_contact["full_name"],
                            title=str(cached_contact["title"]),
                            confidence=str(cached_contact["confidence"]),
                            review_status=str(cached_contact["review_status"]),
                            source_url=cached_contact["source_url"],
                            reused_cached=True,
                            reason_codes=["reused_recent_contact"],
                        )
                    )
                    continue

            # Enforce global + per-company search budget
            if not tracker.can_make_request(require_search_budget=True):
                halted_error = "Contact discovery search/API budget exhausted"
                break

            per_company_tracker = UsageTracker(
                max_web_searches=min(
                    settings.contact_max_searches_per_company,
                    tracker.remaining_web_searches(),
                ),
                max_api_requests=min(2, tracker.remaining_api_requests()),
                max_output_tokens=min(2048, settings.max_output_tokens),
                max_candidates=5,
            )

            try:
                assert ai_client is not None
                sys_prompt, usr_prompt = render_contact_prompt(
                    company_name=cname,
                    company_domain=cdomain,
                    parent_company=parent_co,
                    india_city=c_city,
                    trigger_summary=trig_summary,
                )
                resp = ai_client.run_web_search(
                    system_prompt=sys_prompt,
                    user_prompt=usr_prompt,
                    tracker=per_company_tracker,
                    output_schema=CONTACT_OUTPUT_SCHEMA,
                )
                _merge_usage(tracker, per_company_tracker)

                raw_items, parse_err = parse_contact_payload(resp.text)
                if parse_err is not None and per_company_tracker.can_make_request(
                    require_search_budget=True
                ):
                    per_company_tracker.retries += 1
                    tracker.retries += 1
                    resp = ai_client.run_web_search(
                        system_prompt=sys_prompt,
                        user_prompt=f"{usr_prompt}\nReturn ONLY valid JSON.",
                        tracker=per_company_tracker,
                        output_schema=CONTACT_OUTPUT_SCHEMA,
                    )
                    raw_items, parse_err = parse_contact_payload(resp.text)

                (archive_base / f"company_{cid}.json").write_text(
                    json.dumps(
                        {
                            "company_id": cid,
                            "parse_error": parse_err,
                            "raw_summary": resp.raw_summary,
                        },
                        indent=2,
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )

                if parse_err is not None:
                    counts.failed_companies += 1
                    _record_contact_audit(
                        conn,
                        run_id=int(comp["run_id"]),
                        company_id=cid,
                        action="contact_parse_failed",
                        reason=parse_err,
                    )
                    continue

                verified_pool: list[VerifiedContactResult] = []
                for raw_item in raw_items[:5]:
                    if not isinstance(raw_item, dict):
                        counts.rejected_candidates += 1
                        continue
                    try:
                        cand = ContactCandidateInput(**raw_item)
                    except ValidationError as exc:
                        counts.rejected_candidates += 1
                        _record_contact_audit(
                            conn,
                            run_id=int(comp["run_id"]),
                            company_id=cid,
                            action="contact_schema_rejected",
                            reason=exc.errors()[0]["msg"],
                        )
                        continue

                    if (
                        cand.full_name is not None
                        and require_citation_grounding
                        and (
                            not resp.grounded_urls
                            or normalize_url_for_matching(cand.source_url or "")
                            not in resp.grounded_urls
                        )
                    ):
                        counts.rejected_candidates += 1
                        _record_contact_audit(
                            conn,
                            run_id=int(comp["run_id"]),
                            company_id=cid,
                            action="contact_ungrounded_url_rejected",
                            reason=str(cand.source_url),
                        )
                        continue

                    v_res = verify_contact_candidate(
                        candidate=cand,
                        company_name=cname,
                        company_domain=cdomain,
                        parent_company=parent_co,
                        fetcher=active_fetcher,
                    )
                    if not v_res.accepted:
                        counts.rejected_candidates += 1
                        _record_contact_audit(
                            conn,
                            run_id=int(comp["run_id"]),
                            company_id=cid,
                            action="contact_verification_rejected",
                            reason=json.dumps(
                                {
                                    "full_name": v_res.full_name,
                                    "reasons": v_res.reason_codes,
                                }
                            ),
                        )
                        continue
                    verified_pool.append(v_res)

                if not verified_pool:
                    verified_pool.append(make_not_found_contact())

                selected_id, selected_row = _persist_company_contacts(
                    conn=conn,
                    company_id=cid,
                    run_id=int(comp["run_id"]),
                    candidates=verified_pool,
                )
                counts.processed_companies += 1
                _increment_conf_count(counts, str(selected_row["confidence"]))
                outcomes.append(
                    ContactOutcomeItem(
                        company_id=cid,
                        company_name=cname,
                        company_domain=cdomain,
                        contact_id=selected_id,
                        full_name=selected_row["full_name"],
                        title=str(selected_row["title"]),
                        confidence=str(selected_row["confidence"]),
                        review_status=str(selected_row["review_status"]),
                        source_url=selected_row["source_url"],
                        reason_codes=[str(selected_row.get("reason", "persisted"))],
                    )
                )
            except (ClaudeClientError, BudgetExhaustedError) as exc:
                _merge_usage(tracker, per_company_tracker)
                counts.failed_companies += 1
                halted_error = str(exc)
                _record_contact_audit(
                    conn,
                    run_id=int(comp["run_id"]),
                    company_id=cid,
                    action="contact_lookup_failed",
                    reason=halted_error,
                )
                if isinstance(exc, BudgetExhaustedError):
                    break
            except Exception as exc:
                counts.failed_companies += 1
                halted_error = f"{type(exc).__name__}: {exc}"
                _record_contact_audit(
                    conn,
                    run_id=int(comp["run_id"]),
                    company_id=cid,
                    action="contact_lookup_error",
                    reason=halted_error,
                )

    status = "completed"
    if counts.failed_companies > 0 or halted_error:
        status = "partial" if counts.processed_companies > 0 else "failed"

    return ContactDiscoverySummary(
        status=status,
        counts=counts,
        usage=tracker,
        elapsed_seconds=round(time.monotonic() - started, 3),
        outcomes=outcomes,
        error_message=halted_error,
    )


def _merge_usage(global_tracker: UsageTracker, sub: UsageTracker) -> None:
    global_tracker.input_tokens += sub.input_tokens
    global_tracker.output_tokens += sub.output_tokens
    global_tracker.cache_creation_input_tokens += sub.cache_creation_input_tokens
    global_tracker.cache_read_input_tokens += sub.cache_read_input_tokens
    global_tracker.web_search_requests += sub.web_search_requests
    global_tracker.web_fetch_requests += sub.web_fetch_requests
    global_tracker.api_requests += sub.api_requests
    global_tracker.retries += sub.retries
    global_tracker.unknown_usage_failures += sub.unknown_usage_failures


def _load_verified_companies(
    conn: sqlite3.Connection,
    *,
    run_id: int | None,
    company_id: int | None,
    limit: int | None,
) -> list[sqlite3.Row]:
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'triggers';"
    ).fetchone()
    if has_table is None:
        return []

    clauses = ["t.verification_status = 'verified'"]
    params: list[Any] = []
    if run_id is not None:
        clauses.append("t.run_id = ?")
        params.append(run_id)
    if company_id is not None:
        clauses.append("c.id = ?")
        params.append(company_id)

    where_sql = f"WHERE {' AND '.join(clauses)}"
    limit_sql = "LIMIT ?" if limit is not None else ""
    if limit is not None:
        params.append(limit)

    sql = f"""
        SELECT
            c.id AS company_id,
            c.name AS company_name,
            c.domain AS company_domain,
            c.india_city AS india_city,
            t.id AS trigger_id,
            t.run_id AS run_id,
            t.summary AS trigger_summary,
            t.source_url AS trigger_source_url,
            t.verify_notes AS verify_notes
        FROM companies c
        JOIN triggers t ON t.company_id = c.id
        {where_sql}
        GROUP BY c.id
        ORDER BY MAX(COALESCE(t.event_date, '') ) DESC, c.id ASC
        {limit_sql};
    """
    return list(conn.execute(sql, tuple(params)).fetchall())


def _extract_parent_company(verify_notes: str | None) -> str | None:
    if not verify_notes:
        return None
    try:
        parsed = json.loads(verify_notes)
        if isinstance(parsed, dict):
            prov = parsed.get("discovery_provenance")
            if isinstance(prov, dict) and prov.get("parent_company"):
                return str(prov["parent_company"])
            if parsed.get("parent_company"):
                return str(parsed["parent_company"])
    except json.JSONDecodeError:
        pass
    return None


def _get_recent_contact(
    conn: sqlite3.Connection, company_id: int, recency_days: int
) -> sqlite3.Row | None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=recency_days)).isoformat()
    rows = conn.execute(
        """
        SELECT id, full_name, title, source_url, confidence, review_status, checked_at, created_at
        FROM contacts
        WHERE company_id = ? AND review_status != 'rejected'
        ORDER BY
            CASE review_status WHEN 'approved' THEN 2 ELSE 1 END DESC,
            CASE confidence WHEN 'high' THEN 3 WHEN 'medium' THEN 2 WHEN 'low' THEN 1 ELSE 0 END DESC,
            id ASC;
        """,
        (company_id,),
    ).fetchall()
    for row in rows:
        ts = row["checked_at"] or row["created_at"]
        if row["review_status"] == "approved":
            return row
        if ts and str(ts) >= cutoff:
            return row
    return None


def _persist_company_contacts(
    *,
    conn: sqlite3.Connection,
    company_id: int,
    run_id: int,
    candidates: list[VerifiedContactResult],
) -> tuple[int, dict[str, Any]]:
    """Idempotently persist contacts, protect approved contacts, and select the strongest."""
    now = utc_now_iso()
    # Keep named candidates ahead of not_found placeholders if any named candidate exists
    named = [c for c in candidates if c.full_name is not None]
    to_persist = named if named else [candidates[0]]

    with transaction(conn):
        existing_rows = conn.execute(
            """
            SELECT id, full_name, title, source_url, confidence, review_status
            FROM contacts
            WHERE company_id = ?;
            """,
            (company_id,),
        ).fetchall()

        approved_rows = [r for r in existing_rows if r["review_status"] == "approved"]

        for cand in to_persist:
            match_id: int | None = None
            match_approved = False
            for row in existing_rows:
                if cand.full_name is None and row["full_name"] is None and row["confidence"] == "not_found":
                    match_id = int(row["id"])
                    match_approved = row["review_status"] == "approved"
                    break
                if cand.full_name is not None and row["full_name"] is not None:
                    same_name = cand.full_name.lower() == str(row["full_name"]).lower()
                    same_url = False
                    if cand.source_url and row["source_url"]:
                        try:
                            same_url = canonicalize_url(cand.source_url) == canonicalize_url(
                                str(row["source_url"])
                            )
                        except ValueError:
                            pass
                    if same_name or same_url:
                        match_id = int(row["id"])
                        match_approved = row["review_status"] == "approved"
                        break

            # Never overwrite manually approved contacts
            if match_approved:
                continue

            if match_id is not None:
                conn.execute(
                    """
                    UPDATE contacts
                    SET title = ?, profile_url = ?, source_url = ?, confidence = ?, checked_at = ?
                    WHERE id = ?;
                    """,
                    (
                        cand.title,
                        cand.profile_url,
                        cand.source_url,
                        cand.verified_confidence.value,
                        now,
                        match_id,
                    ),
                )
                contact_id = match_id
            else:
                cur = conn.execute(
                    """
                    INSERT INTO contacts (
                        company_id, full_name, title, profile_url, source_url,
                        confidence, review_status, checked_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        company_id,
                        cand.full_name,
                        cand.title,
                        cand.profile_url,
                        cand.source_url,
                        cand.verified_confidence.value,
                        cand.review_status.value,
                        now,
                        now,
                    ),
                )
                contact_id = int(cur.lastrowid)

            conn.execute(
                """
                INSERT INTO contact_verification_details (
                    contact_id, employer, role_scope, ai_confidence, verified_confidence,
                    confidence_reason, evidence_quote, evidence_date, verification_notes_json,
                    is_selected, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(contact_id) DO UPDATE SET
                    employer = excluded.employer,
                    role_scope = excluded.role_scope,
                    ai_confidence = excluded.ai_confidence,
                    verified_confidence = excluded.verified_confidence,
                    confidence_reason = excluded.confidence_reason,
                    evidence_quote = excluded.evidence_quote,
                    evidence_date = excluded.evidence_date,
                    verification_notes_json = excluded.verification_notes_json,
                    updated_at = excluded.updated_at;
                """,
                (
                    contact_id,
                    cand.employer,
                    cand.role_scope,
                    cand.ai_confidence.value,
                    cand.verified_confidence.value,
                    cand.confidence_reason,
                    cand.evidence_quote,
                    cand.evidence_date,
                    json.dumps(
                        {
                            "reason_codes": cand.reason_codes,
                            "needs_human_review": cand.needs_human_review,
                        }
                    ),
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
                VALUES (?, 'contact', ?, 'contact_verification', ?, ?, ?);
                """,
                (
                    run_id,
                    contact_id,
                    f"contact_confidence_{cand.verified_confidence.value}",
                    json.dumps(
                        {
                            "company_id": company_id,
                            "ai_confidence": cand.ai_confidence.value,
                            "verified_confidence": cand.verified_confidence.value,
                            "reason_codes": cand.reason_codes,
                        }
                    ),
                    now,
                ),
            )

        # Select the strongest non-rejected contact (preferring approved)
        all_company_contacts = conn.execute(
            """
            SELECT id, full_name, title, source_url, confidence, review_status
            FROM contacts
            WHERE company_id = ? AND review_status != 'rejected'
            ORDER BY
                CASE review_status WHEN 'approved' THEN 2 ELSE 1 END DESC,
                CASE confidence WHEN 'high' THEN 3 WHEN 'medium' THEN 2 WHEN 'low' THEN 1 ELSE 0 END DESC,
                id ASC;
            """,
            (company_id,),
        ).fetchall()
        selected = all_company_contacts[0]
        selected_id = int(selected["id"])

        conn.execute(
            """
            UPDATE contact_verification_details
            SET is_selected = CASE WHEN contact_id = ? THEN 1 ELSE 0 END
            WHERE contact_id IN (SELECT id FROM contacts WHERE company_id = ?);
            """,
            (selected_id, company_id),
        )
        # Update run contacts_found count for named contacts
        named_cnt = conn.execute(
            """
            SELECT COUNT(DISTINCT c.company_id) AS cnt
            FROM contacts c
            JOIN triggers t ON t.company_id = c.company_id
            WHERE t.run_id = ? AND c.full_name IS NOT NULL AND c.review_status != 'rejected';
            """,
            (run_id,),
        ).fetchone()["cnt"]
        conn.execute("UPDATE runs SET contacts_found = ? WHERE id = ?;", (int(named_cnt), run_id))

        return selected_id, {
            "full_name": selected["full_name"],
            "title": selected["title"],
            "source_url": selected["source_url"],
            "confidence": selected["confidence"],
            "review_status": selected["review_status"],
            "reason": "approved_preserved" if approved_rows else "strongest_selected",
        }


def _record_contact_audit(
    conn: sqlite3.Connection,
    *,
    run_id: int,
    company_id: int,
    action: str,
    reason: str,
) -> None:
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
            VALUES (?, 'company', ?, 'contact_discovery', ?, ?, ?);
            """,
            (run_id, company_id, action, reason, utc_now_iso()),
        )


def _increment_conf_count(counts: ContactDiscoveryCounts, confidence: str) -> None:
    if confidence == "high":
        counts.high += 1
    elif confidence == "medium":
        counts.medium += 1
    elif confidence == "low":
        counts.low += 1
    else:
        counts.not_found += 1
