"""Database-backed query and review services for the Phase 6 FastAPI dashboard."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path
from typing import Any

from app.config import Settings, normalize_city
from app.db import check_db_health, connection_context, init_db, transaction, utc_now_iso
from app.schemas import Channel, DraftKind, LinkedInSubtype
from app.services.draft_manager import save_new_draft_version
from app.services.exporter import sanitize_csv_cell
from app.services.fact_checker import fact_check_draft
from app.services.outreach_context import build_outreach_context, select_qualified_leads
from app.services.product_knowledge import ProductKnowledgeRegistry


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?;",
        (table_name,),
    ).fetchone()
    return row is not None


def _safe_json_loads(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except json.JSONDecodeError:
        return {}


def get_dashboard_summary(db_path: Path, settings: Settings) -> dict[str, Any]:
    """Return real DB metrics, distributions, usage totals, and assignment checklist."""
    empty_summary: dict[str, Any] = {
        "metrics": {
            "discovered_companies": 0,
            "verified_companies": 0,
            "rejected_triggers": 0,
            "needs_review_triggers": 0,
            "pending_triggers": 0,
            "named_finance_contacts": 0,
            "qualified_leads": 0,
            "drafts_total": 0,
            "approved_drafts": 0,
            "total_runs": 0,
        },
        "usage": {
            "input_tokens": 0,
            "output_tokens": 0,
            "web_search_requests": 0,
            "api_requests": 0,
        },
        "priority_distribution": {"High": 0, "Medium": 0, "Low": 0},
        "contact_confidence_distribution": {
            "high": 0,
            "medium": 0,
            "low": 0,
            "not_found": 0,
        },
        "credentials": {
            "ai_provider": settings.active_ai_provider(),
            "api_key_configured": bool(
                settings.anthropic_api_key.get_secret_value().strip()
                or settings.gemini_api_key.get_secret_value().strip()
            ),
            "model_configured": bool(
                settings.anthropic_model.strip() or settings.gemini_model.strip()
            ),
            "active_model": settings.active_model_name() or None,
            "anthropic_model": settings.anthropic_model or None,
            "gemini_api_key_configured": bool(settings.gemini_api_key.get_secret_value().strip()),
            "gemini_model": settings.gemini_model or None,
            "has_ai_credentials": settings.has_ai_credentials(),
        },
        "deliverables": {
            "verified_companies_target": "10-15",
            "verified_companies_current": 0,
            "named_contacts_current": 0,
            "approved_first_touch_target": 5,
            "approved_first_touch_current": 0,
            "approved_first_touch_channels": [],
            "approved_followup_current": 0,
            "approved_objection_current": 0,
        },
    }
    if not db_path.is_file():
        return empty_summary

    with connection_context(db_path) as conn:
        if not _table_exists(conn, "companies"):
            return empty_summary

        discovered = int(conn.execute("SELECT COUNT(*) AS c FROM companies;").fetchone()["c"])
        verified_cos = int(
            conn.execute(
                "SELECT COUNT(DISTINCT company_id) AS c FROM triggers WHERE verification_status = 'verified';"
            ).fetchone()["c"]
        )
        trig_counts = {"pending": 0, "verified": 0, "rejected": 0, "needs_review": 0}
        for r in conn.execute(
            "SELECT verification_status, COUNT(*) AS c FROM triggers GROUP BY verification_status;"
        ).fetchall():
            trig_counts[str(r["verification_status"])] = int(r["c"])

        named_contacts = int(
            conn.execute(
                "SELECT COUNT(DISTINCT company_id) AS c FROM contacts WHERE full_name IS NOT NULL AND review_status != 'rejected';"
            ).fetchone()["c"]
        )

        conf_dist = {"high": 0, "medium": 0, "low": 0, "not_found": 0}
        for r in conn.execute(
            "SELECT confidence, COUNT(*) AS c FROM contacts WHERE review_status != 'rejected' GROUP BY confidence;"
        ).fetchall():
            conf_dist[str(r["confidence"])] = int(r["c"])

        qualified_leads = 0
        prio_dist = {"High": 0, "Medium": 0, "Low": 0}
        if _table_exists(conn, "company_scores"):
            qualified_leads = int(
                conn.execute("SELECT COUNT(*) AS c FROM company_scores;").fetchone()["c"]
            )
            for r in conn.execute(
                "SELECT priority, COUNT(*) AS c FROM company_scores GROUP BY priority;"
            ).fetchall():
                prio_dist[str(r["priority"])] = int(r["c"])

        drafts_total = 0
        approved_drafts = 0
        approved_first = 0
        approved_channels: set[str] = set()
        approved_followup = 0
        approved_objection = 0
        if _table_exists(conn, "draft_metadata"):
            drafts_total = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM draft_metadata WHERE is_latest = 1 AND lifecycle_status != 'rejected';"
                ).fetchone()["c"]
            )
            for r in conn.execute(
                """
                SELECT d.channel, d.kind
                FROM drafts d
                JOIN draft_metadata dm ON dm.draft_id = d.id
                WHERE dm.is_latest = 1 AND d.status = 'approved' AND dm.lifecycle_status = 'approved';
                """
            ).fetchall():
                approved_drafts += 1
                if r["kind"] == "first":
                    approved_first += 1
                    approved_channels.add(str(r["channel"]))
                elif r["kind"] == "followup":
                    approved_followup += 1
                elif r["kind"] == "objection":
                    approved_objection += 1

        runs_rows = conn.execute(
            "SELECT input_tokens, output_tokens, params_json FROM runs;"
        ).fetchall()
        total_in = 0
        total_out = 0
        total_searches = 0
        total_api_reqs = 0
        for r in runs_rows:
            total_in += int(r["input_tokens"] or 0)
            total_out += int(r["output_tokens"] or 0)
            p = _safe_json_loads(r["params_json"])
            usage = p.get("usage") if isinstance(p.get("usage"), dict) else {}
            total_searches += int(usage.get("web_search_requests") or 0)
            total_api_reqs += int(usage.get("api_requests") or 0)

        empty_summary["metrics"] = {
            "discovered_companies": discovered,
            "verified_companies": verified_cos,
            "rejected_triggers": trig_counts["rejected"],
            "needs_review_triggers": trig_counts["needs_review"],
            "pending_triggers": trig_counts["pending"],
            "named_finance_contacts": named_contacts,
            "qualified_leads": qualified_leads,
            "drafts_total": drafts_total,
            "approved_drafts": approved_drafts,
            "total_runs": len(runs_rows),
        }
        empty_summary["usage"] = {
            "input_tokens": total_in,
            "output_tokens": total_out,
            "web_search_requests": total_searches,
            "api_requests": total_api_reqs,
        }
        empty_summary["priority_distribution"] = prio_dist
        empty_summary["contact_confidence_distribution"] = conf_dist
        empty_summary["deliverables"].update(
            {
                "verified_companies_current": verified_cos,
                "named_contacts_current": named_contacts,
                "approved_first_touch_current": approved_first,
                "approved_first_touch_channels": sorted(approved_channels),
                "approved_followup_current": approved_followup,
                "approved_objection_current": approved_objection,
            }
        )
        return empty_summary


def get_dashboard_funnel(db_path: Path) -> dict[str, Any]:
    """Return pipeline funnel stage counts from SQLite."""
    stages = [
        {"stage": "discovered", "label": "Discovered Companies", "count": 0},
        {"stage": "verified", "label": "Verified Triggers", "count": 0},
        {"stage": "contacts_found", "label": "Named Contacts", "count": 0},
        {"stage": "qualified", "label": "Qualified & Scored", "count": 0},
        {"stage": "drafted", "label": "Outreach Drafted", "count": 0},
        {"stage": "approved", "label": "Human Approved", "count": 0},
    ]
    if not db_path.is_file():
        return {"stages": stages}

    with connection_context(db_path) as conn:
        if not _table_exists(conn, "companies"):
            return {"stages": stages}
        stages[0]["count"] = int(conn.execute("SELECT COUNT(*) AS c FROM companies;").fetchone()["c"])
        stages[1]["count"] = int(
            conn.execute(
                "SELECT COUNT(DISTINCT company_id) AS c FROM triggers WHERE verification_status = 'verified';"
            ).fetchone()["c"]
        )
        stages[2]["count"] = int(
            conn.execute(
                "SELECT COUNT(DISTINCT company_id) AS c FROM contacts WHERE full_name IS NOT NULL AND review_status != 'rejected';"
            ).fetchone()["c"]
        )
        if _table_exists(conn, "company_scores"):
            stages[3]["count"] = int(
                conn.execute("SELECT COUNT(*) AS c FROM company_scores;").fetchone()["c"]
            )
        if _table_exists(conn, "draft_metadata"):
            stages[4]["count"] = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM draft_metadata WHERE is_latest = 1 AND lifecycle_status != 'rejected';"
                ).fetchone()["c"]
            )
            stages[5]["count"] = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM draft_metadata WHERE is_latest = 1 AND lifecycle_status = 'approved';"
                ).fetchone()["c"]
            )
    return {"stages": stages}


def get_dashboard_activity(db_path: Path, limit: int = 20) -> dict[str, Any]:
    """Return recent audit logs and run activity."""
    if not db_path.is_file():
        return {"items": []}
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "audit_logs"):
            return {"items": []}
        rows = conn.execute(
            """
            SELECT id, run_id, entity_type, entity_id, stage, action, reason, created_at
            FROM audit_logs
            ORDER BY id DESC
            LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        items = [
            {
                "id": int(r["id"]),
                "run_id": r["run_id"],
                "entity_type": str(r["entity_type"]),
                "entity_id": r["entity_id"],
                "stage": str(r["stage"]),
                "action": str(r["action"]),
                "reason": r["reason"],
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]
        return {"items": items}


def list_companies(
    db_path: Path,
    *,
    q: str | None = None,
    city: str | None = None,
    min_score: int | None = None,
    priority: str | None = None,
    verification_status: str | None = None,
    contact_confidence: str | None = None,
    sort_by: str = "score",
    sort_dir: str = "desc",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """Paginated, filtered, and sorted company lead list backed by SQLite."""
    if not db_path.is_file():
        return {"items": [], "total": 0, "page": page, "page_size": page_size}

    with connection_context(db_path) as conn:
        if not _table_exists(conn, "companies"):
            return {"items": [], "total": 0, "page": page, "page_size": page_size}

        has_scores = _table_exists(conn, "company_scores")
        score_join = "LEFT JOIN company_scores cs ON cs.company_id = c.id" if has_scores else ""
        priority_col = "cs.priority AS priority" if has_scores else "NULL AS priority"
        total_score_col = "COALESCE(cs.total_score, CAST(c.score AS INTEGER)) AS lead_score" if has_scores else "CAST(c.score AS INTEGER) AS lead_score"

        rows = conn.execute(
            f"""
            SELECT
                c.id, c.name, c.domain, c.hq_country, c.india_city, c.industry,
                c.why_now, c.created_at, c.updated_at,
                {total_score_col},
                {priority_col}
            FROM companies c
            {score_join}
            ORDER BY c.id ASC;
            """
        ).fetchall()

        enriched: list[dict[str, Any]] = []
        for r in rows:
            cid = int(r["id"])
            trig = _get_primary_trigger_for_company(conn, cid)
            cont = _get_primary_contact_for_company(conn, cid)
            item = {
                "id": cid,
                "name": str(r["name"]),
                "domain": str(r["domain"]),
                "hq_country": r["hq_country"],
                "india_city": r["india_city"],
                "industry": r["industry"],
                "score": int(r["lead_score"] or 0),
                "priority": r["priority"] or ("High" if (r["lead_score"] or 0) >= 6 else ("Medium" if (r["lead_score"] or 0) >= 4 else "Low")),
                "why_now": r["why_now"],
                "trigger_id": trig["id"] if trig else None,
                "trigger_summary": trig["summary"] if trig else None,
                "event_date": trig["event_date"] if trig else None,
                "source_url": trig["source_url"] if trig else None,
                "verification_status": trig["verification_status"] if trig else "pending",
                "source_origin": _extract_source_origin(trig["verify_notes"] if trig else None),
                "contact_id": cont["id"] if cont else None,
                "contact_name": cont["full_name"] if cont else None,
                "contact_title": cont["title"] if cont else "Finance Head (India)",
                "contact_confidence": cont["confidence"] if cont else "not_found",
                "contact_source_url": cont["source_url"] if cont else None,
            }
            if _matches_company_filters(
                item,
                q=q,
                city=city,
                min_score=min_score,
                priority=priority,
                verification_status=verification_status,
                contact_confidence=contact_confidence,
            ):
                enriched.append(item)

        reverse = sort_dir.lower() == "desc"
        sort_keys = {
            "score": lambda x: (int(x["score"]), str(x["event_date"] or ""), -x["id"]),
            "name": lambda x: (str(x["name"]).lower(), x["id"]),
            "event_date": lambda x: (str(x["event_date"] or ""), int(x["score"]), x["id"]),
            "city": lambda x: (str(x["india_city"] or "").lower(), int(x["score"])),
            "id": lambda x: x["id"],
        }
        key_fn = sort_keys.get(sort_by, sort_keys["score"])
        enriched.sort(key=key_fn, reverse=reverse)

        total = len(enriched)
        offset = (page - 1) * page_size
        return {
            "items": enriched[offset : offset + page_size],
            "total": total,
            "page": page,
            "page_size": page_size,
        }


def get_company_detail(db_path: Path, company_id: int) -> dict[str, Any] | None:
    if not db_path.is_file():
        return None
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "companies"):
            return None
        comp = conn.execute("SELECT * FROM companies WHERE id = ?;", (company_id,)).fetchone()
        if comp is None:
            return None

        evidence = get_company_evidence(db_path, company_id) or {"triggers": []}
        contacts = get_company_contacts(db_path, company_id) or {"contacts": []}
        score = get_company_score(db_path, company_id)
        drafts = list_drafts(db_path, company_id=company_id, page=1, page_size=50)["items"]
        history = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, run_id, entity_type, entity_id, stage, action, reason, created_at
                FROM audit_logs
                WHERE (entity_type = 'company' AND entity_id = ?)
                   OR (entity_type = 'trigger' AND entity_id IN (SELECT id FROM triggers WHERE company_id = ?))
                   OR (entity_type = 'contact' AND entity_id IN (SELECT id FROM contacts WHERE company_id = ?))
                   OR (entity_type = 'draft' AND entity_id IN (SELECT id FROM drafts WHERE company_id = ?))
                ORDER BY id DESC
                LIMIT 50;
                """,
                (company_id, company_id, company_id, company_id),
            ).fetchall()
        ]
        return {
            "company": dict(comp),
            "triggers": evidence["triggers"],
            "contacts": contacts["contacts"],
            "score": score,
            "drafts": drafts,
            "review_history": history,
        }


def get_company_evidence(db_path: Path, company_id: int) -> dict[str, Any] | None:
    if not db_path.is_file():
        return None
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "companies"):
            return None
        comp = conn.execute("SELECT id, name, domain FROM companies WHERE id = ?;", (company_id,)).fetchone()
        if comp is None:
            return None
        rows = conn.execute(
            "SELECT * FROM triggers WHERE company_id = ? ORDER BY id DESC;", (company_id,)
        ).fetchall()
        triggers = []
        for r in rows:
            item = dict(r)
            item["verify_notes_parsed"] = _safe_json_loads(r["verify_notes"])
            item["source_origin"] = _extract_source_origin(r["verify_notes"])
            triggers.append(item)
        return {"company": dict(comp), "triggers": triggers}


def get_company_contacts(db_path: Path, company_id: int) -> dict[str, Any] | None:
    if not db_path.is_file():
        return None
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "companies"):
            return None
        comp = conn.execute("SELECT id, name, domain FROM companies WHERE id = ?;", (company_id,)).fetchone()
        if comp is None:
            return None
        has_details = _table_exists(conn, "contact_verification_details")
        if has_details:
            rows = conn.execute(
                """
                SELECT c.*, cvd.employer, cvd.role_scope, cvd.ai_confidence, cvd.verified_confidence,
                       cvd.confidence_reason, cvd.evidence_quote, cvd.evidence_date,
                       cvd.verification_notes_json, cvd.is_selected
                FROM contacts c
                LEFT JOIN contact_verification_details cvd ON cvd.contact_id = c.id
                WHERE c.company_id = ?
                ORDER BY COALESCE(cvd.is_selected, 0) DESC, c.id ASC;
                """,
                (company_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM contacts WHERE company_id = ? ORDER BY id ASC;", (company_id,)
            ).fetchall()
        contacts = []
        for r in rows:
            d = dict(r)
            if "verification_notes_json" in d:
                d["verification_notes"] = _safe_json_loads(d["verification_notes_json"])
            contacts.append(d)
        return {"company": dict(comp), "contacts": contacts}


def get_company_score(db_path: Path, company_id: int) -> dict[str, Any] | None:
    if not db_path.is_file():
        return None
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "company_scores"):
            return None
        row = conn.execute(
            "SELECT * FROM company_scores WHERE company_id = ?;", (company_id,)
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["score_breakdown"] = _safe_json_loads(d["score_breakdown_json"])
        d["why_now_details"] = _safe_json_loads(d["why_now_json"])
        return d


def list_verification_records(
    db_path: Path,
    *,
    status_filter: str | None = None,
    run_id: int | None = None,
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    if not db_path.is_file():
        return {"items": [], "total": 0, "page": page, "page_size": page_size}
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "triggers"):
            return {"items": [], "total": 0, "page": page, "page_size": page_size}
        clauses: list[str] = []
        params: list[Any] = []
        if status_filter:
            clauses.append("t.verification_status = ?")
            params.append(status_filter)
        if run_id is not None:
            clauses.append("t.run_id = ?")
            params.append(run_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        total = int(
            conn.execute(f"SELECT COUNT(*) AS c FROM triggers t {where_sql};", tuple(params)).fetchone()["c"]
        )
        offset = (page - 1) * page_size
        rows = conn.execute(
            f"""
            SELECT t.*, c.name AS company_name, c.domain AS company_domain, c.india_city
            FROM triggers t
            JOIN companies c ON c.id = t.company_id
            {where_sql}
            ORDER BY t.id DESC
            LIMIT ? OFFSET ?;
            """,
            (*params, page_size, offset),
        ).fetchall()
        items = []
        for r in rows:
            item = dict(r)
            parsed = _safe_json_loads(r["verify_notes"])
            item["verify_notes_parsed"] = parsed
            item["source_origin"] = _extract_source_origin(r["verify_notes"])
            item["reason_codes"] = parsed.get("reason_codes", [])
            items.append(item)
        return {"items": items, "total": total, "page": page, "page_size": page_size}


def get_verification_detail(db_path: Path, trigger_id: int) -> dict[str, Any] | None:
    if not db_path.is_file():
        return None
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "triggers"):
            return None
        row = conn.execute(
            """
            SELECT t.*, c.name AS company_name, c.domain AS company_domain, c.india_city
            FROM triggers t
            JOIN companies c ON c.id = t.company_id
            WHERE t.id = ?;
            """,
            (trigger_id,),
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["verify_notes_parsed"] = _safe_json_loads(row["verify_notes"])
        item["source_origin"] = _extract_source_origin(row["verify_notes"])
        return item


def review_verification_record(
    db_path: Path,
    *,
    trigger_id: int,
    decision: str,
    notes: str,
) -> dict[str, Any]:
    """Apply explicit human review to a trigger while respecting mandatory evidence rules."""
    if decision not in {"verified", "rejected", "needs_review"}:
        raise ValueError("decision must be verified, rejected, or needs_review")
    if not notes.strip():
        raise ValueError("Review notes are required")
    init_db(db_path)
    with connection_context(db_path) as conn:
        row = conn.execute("SELECT * FROM triggers WHERE id = ?;", (trigger_id,)).fetchone()
        if row is None:
            raise KeyError(f"Trigger #{trigger_id} not found")

        parsed_notes = _safe_json_loads(row["verify_notes"])
        auto_reasons = parsed_notes.get("reason_codes") or []
        if decision == "verified":
            if not row["event_date"]:
                raise ValueError("Cannot mark trigger verified without an event_date")
            if not row["source_url"]:
                raise ValueError("Cannot mark trigger verified without a source_url")
            blocking_auto = {
                "ssrf_blocked",
                "unsupported_scheme",
                "unsafe_port",
                "non_india_event",
                "stale_event_in_recent_article",
                "event_outside_window",
            }
            if set(auto_reasons) & blocking_auto:
                raise ValueError(
                    f"Cannot manually verify trigger with blocking automated contradiction: {', '.join(sorted(set(auto_reasons) & blocking_auto))}"
                )

        now = utc_now_iso()
        parsed_notes["human_review"] = {
            "decision": decision,
            "notes": notes.strip(),
            "reviewed_at": now,
            "previous_status": str(row["verification_status"]),
        }
        rejection_reason = notes.strip() if decision == "rejected" else row["rejection_reason"]
        if decision == "verified":
            rejection_reason = None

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
                (decision, json.dumps(parsed_notes), rejection_reason, now, trigger_id),
            )
            conn.execute(
                """
                INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
                VALUES (?, 'trigger', ?, 'human_review', ?, ?, ?);
                """,
                (
                    row["run_id"],
                    trigger_id,
                    f"trigger_human_{decision}",
                    notes.strip(),
                    now,
                ),
            )
            # Keep run counts in sync
            cnt_row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN verification_status = 'verified' THEN 1 ELSE 0 END) AS v,
                    SUM(CASE WHEN verification_status = 'rejected' THEN 1 ELSE 0 END) AS r
                FROM triggers WHERE run_id = ?;
                """,
                (row["run_id"],),
            ).fetchone()
            conn.execute(
                "UPDATE runs SET verified = ?, rejected = ? WHERE id = ?;",
                (int(cnt_row["v"] or 0), int(cnt_row["r"] or 0), row["run_id"]),
            )
        return get_verification_detail(db_path, trigger_id) or {}


def list_contacts(
    db_path: Path,
    *,
    confidence: str | None = None,
    review_status: str | None = None,
    company_id: int | None = None,
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    if not db_path.is_file():
        return {"items": [], "total": 0, "page": page, "page_size": page_size}
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "contacts"):
            return {"items": [], "total": 0, "page": page, "page_size": page_size}
        clauses: list[str] = []
        params: list[Any] = []
        if confidence:
            clauses.append("ct.confidence = ?")
            params.append(confidence)
        if review_status:
            clauses.append("ct.review_status = ?")
            params.append(review_status)
        if company_id is not None:
            clauses.append("ct.company_id = ?")
            params.append(company_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        total = int(
            conn.execute(f"SELECT COUNT(*) AS c FROM contacts ct {where_sql};", tuple(params)).fetchone()["c"]
        )
        offset = (page - 1) * page_size
        has_details = _table_exists(conn, "contact_verification_details")
        detail_cols = (
            ", cvd.employer, cvd.role_scope, cvd.confidence_reason, cvd.evidence_quote, cvd.evidence_date, cvd.is_selected"
            if has_details
            else ", NULL AS employer, NULL AS role_scope, NULL AS confidence_reason, NULL AS evidence_quote, NULL AS evidence_date, 1 AS is_selected"
        )
        detail_join = "LEFT JOIN contact_verification_details cvd ON cvd.contact_id = ct.id" if has_details else ""
        rows = conn.execute(
            f"""
            SELECT ct.*, c.name AS company_name, c.domain AS company_domain, c.india_city
                   {detail_cols}
            FROM contacts ct
            JOIN companies c ON c.id = ct.company_id
            {detail_join}
            {where_sql}
            ORDER BY ct.id DESC
            LIMIT ? OFFSET ?;
            """,
            (*params, page_size, offset),
        ).fetchall()
        return {
            "items": [dict(r) for r in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }


def get_contact_detail(db_path: Path, contact_id: int) -> dict[str, Any] | None:
    if not db_path.is_file():
        return None
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "contacts"):
            return None
        has_details = _table_exists(conn, "contact_verification_details")
        detail_cols = (
            ", cvd.employer, cvd.role_scope, cvd.ai_confidence, cvd.verified_confidence, cvd.confidence_reason, cvd.evidence_quote, cvd.evidence_date, cvd.verification_notes_json, cvd.is_selected"
            if has_details
            else ""
        )
        detail_join = "LEFT JOIN contact_verification_details cvd ON cvd.contact_id = ct.id" if has_details else ""
        row = conn.execute(
            f"""
            SELECT ct.*, c.name AS company_name, c.domain AS company_domain, c.india_city
                   {detail_cols}
            FROM contacts ct
            JOIN companies c ON c.id = ct.company_id
            {detail_join}
            WHERE ct.id = ?;
            """,
            (contact_id,),
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        if "verification_notes_json" in item:
            item["verification_notes"] = _safe_json_loads(item["verification_notes_json"])
        return item


def review_contact_record(
    db_path: Path,
    *,
    contact_id: int,
    decision: str,
    notes: str,
) -> dict[str, Any]:
    """Approve or reject a contact while enforcing evidence constraints."""
    if decision not in {"approved", "rejected", "pending"}:
        raise ValueError("decision must be approved, rejected, or pending")
    if not notes.strip():
        raise ValueError("Review notes are required")
    init_db(db_path)
    with connection_context(db_path) as conn:
        row = conn.execute("SELECT * FROM contacts WHERE id = ?;", (contact_id,)).fetchone()
        if row is None:
            raise KeyError(f"Contact #{contact_id} not found")
        if decision == "approved":
            if row["confidence"] == "not_found" or row["full_name"] is None:
                raise ValueError("Cannot approve a role-only not_found placeholder as a verified person")
            if not row["source_url"]:
                raise ValueError("Cannot approve a named contact without an evidence source_url")

        now = utc_now_iso()
        with transaction(conn):
            conn.execute(
                "UPDATE contacts SET review_status = ?, checked_at = ? WHERE id = ?;",
                (decision, now, contact_id),
            )
            conn.execute(
                """
                INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
                VALUES (NULL, 'contact', ?, 'human_review', ?, ?, ?);
                """,
                (contact_id, f"contact_{decision}", notes.strip(), now),
            )
        return get_contact_detail(db_path, contact_id) or {}


def list_drafts(
    db_path: Path,
    *,
    company_id: int | None = None,
    channel: str | None = None,
    kind: str | None = None,
    lifecycle_status: str | None = None,
    include_history: bool = False,
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    if not db_path.is_file():
        return {"items": [], "total": 0, "page": page, "page_size": page_size}
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "drafts") or not _table_exists(conn, "draft_metadata"):
            return {"items": [], "total": 0, "page": page, "page_size": page_size}
        clauses: list[str] = []
        params: list[Any] = []
        if not include_history:
            clauses.append("dm.is_latest = 1")
        if company_id is not None:
            clauses.append("d.company_id = ?")
            params.append(company_id)
        if channel:
            clauses.append("d.channel = ?")
            params.append(channel)
        if kind:
            clauses.append("d.kind = ?")
            params.append(kind)
        if lifecycle_status:
            clauses.append("dm.lifecycle_status = ?")
            params.append(lifecycle_status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS c FROM drafts d JOIN draft_metadata dm ON dm.draft_id = d.id {where_sql};",
                tuple(params),
            ).fetchone()["c"]
        )
        offset = (page - 1) * page_size
        rows = conn.execute(
            f"""
            SELECT d.*, dm.parent_draft_id, dm.version, dm.is_latest, dm.lifecycle_status,
                   dm.linkedin_subtype, dm.relative_timing_days, dm.evidence_snapshot_json,
                   dm.fact_check_details_json, dm.cta, dm.personalization_reason,
                   dm.review_reason, dm.reviewed_at,
                   c.name AS company_name, c.domain AS company_domain, c.india_city,
                   t.summary AS trigger_summary, t.event_date, t.source_url AS trigger_source_url,
                   ct.full_name AS contact_name, ct.title AS contact_title, ct.confidence AS contact_confidence
            FROM drafts d
            JOIN draft_metadata dm ON dm.draft_id = d.id
            JOIN companies c ON c.id = d.company_id
            JOIN triggers t ON t.id = d.trigger_id
            LEFT JOIN contacts ct ON ct.id = d.contact_id
            {where_sql}
            ORDER BY d.id DESC
            LIMIT ? OFFSET ?;
            """,
            (*params, page_size, offset),
        ).fetchall()
        items = []
        for r in rows:
            item = dict(r)
            item["fact_check_details"] = _safe_json_loads(r["fact_check_details_json"])
            item["evidence_snapshot"] = _safe_json_loads(r["evidence_snapshot_json"])
            items.append(item)
        return {"items": items, "total": total, "page": page, "page_size": page_size}


def get_draft_detail(db_path: Path, draft_id: int) -> dict[str, Any] | None:
    if not db_path.is_file():
        return None
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "drafts") or not _table_exists(conn, "draft_metadata"):
            return None
        row = conn.execute(
            """
            SELECT d.*, dm.parent_draft_id, dm.version, dm.is_latest, dm.lifecycle_status,
                   dm.linkedin_subtype, dm.relative_timing_days, dm.content_hash, dm.context_hash,
                   dm.evidence_snapshot_json, dm.fact_check_details_json, dm.prompt_version,
                   dm.model_id, dm.cta, dm.personalization_reason, dm.review_reason, dm.reviewed_at,
                   c.name AS company_name, c.domain AS company_domain, c.india_city,
                   t.summary AS trigger_summary, t.event_date, t.source_url AS trigger_source_url,
                   ct.full_name AS contact_name, ct.title AS contact_title, ct.confidence AS contact_confidence
            FROM drafts d
            JOIN draft_metadata dm ON dm.draft_id = d.id
            JOIN companies c ON c.id = d.company_id
            JOIN triggers t ON t.id = d.trigger_id
            LEFT JOIN contacts ct ON ct.id = d.contact_id
            WHERE d.id = ?;
            """,
            (draft_id,),
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["fact_check_details"] = _safe_json_loads(row["fact_check_details_json"])
        item["evidence_snapshot"] = _safe_json_loads(row["evidence_snapshot_json"])

        # Include version history for the same company + kind + channel
        hist = conn.execute(
            """
            SELECT d.id, d.subject, d.fact_check_status, d.status, d.created_at,
                   dm.version, dm.is_latest, dm.lifecycle_status, dm.model_id
            FROM drafts d
            JOIN draft_metadata dm ON dm.draft_id = d.id
            WHERE d.company_id = ? AND d.kind = ? AND d.channel = ?
            ORDER BY dm.version DESC, d.id DESC;
            """,
            (row["company_id"], row["kind"], row["channel"]),
        ).fetchall()
        item["versions"] = [dict(v) for v in hist]
        return item


def create_manual_draft(
    settings: Settings,
    *,
    company_id: int,
    channel: str,
    kind: str,
    subject: str | None,
    body: str,
    cta: str = "Manual outreach CTA",
    linkedin_subtype: str | None = None,
    parent_draft_id: int | None = None,
) -> dict[str, Any]:
    """Create a human-authored outreach draft for a verified company and run fact-checking."""
    init_db(settings.database_path)
    reg = ProductKnowledgeRegistry.load()
    ch = Channel(channel)
    dk = DraftKind(kind)
    sub = LinkedInSubtype(linkedin_subtype) if linkedin_subtype else (
        LinkedInSubtype.DIRECT_MESSAGE if ch == Channel.LINKEDIN else None
    )
    if ch == Channel.LINKEDIN:
        subject = None

    with connection_context(settings.database_path) as conn:
        sel = select_qualified_leads(
            conn, settings, company_id=company_id, limit=1, explicit_channel=ch
        )
        if not sel.leads:
            raise ValueError(
                f"Company #{company_id} does not have an eligible verified GCC trigger"
            )
        lead = sel.leads[0]
        ctx = build_outreach_context(
            lead,
            registry=reg,
            channel=ch,
            draft_type=dk,
            parent_draft_id=parent_draft_id,
        )
        ev_ids = [e.evidence_id for e in ctx.evidence_items if e.kind in {"verified_fact", "approved_capability"}]
        fc = fact_check_draft(
            subject=subject,
            body=body,
            channel=ch,
            draft_type=dk,
            linkedin_subtype=sub,
            evidence_ids=ev_ids,
            context=ctx,
            registry=reg,
        )
        draft_id = save_new_draft_version(
            conn,
            context=ctx,
            channel=ch,
            draft_type=dk,
            linkedin_subtype=sub,
            subject=subject,
            body=body,
            cta=cta,
            personalization_reason="Manually authored draft",
            fact_check=fc,
            prompt_version="manual",
            model_id="human_author",
            parent_draft_id=parent_draft_id,
            relative_timing_days=5 if dk == DraftKind.FOLLOWUP else None,
            audit_action="draft_created_manually",
        )
    return get_draft_detail(settings.database_path, draft_id) or {}


def list_runs(db_path: Path, *, page: int = 1, page_size: int = 25) -> dict[str, Any]:
    if not db_path.is_file():
        return {"items": [], "total": 0, "page": page, "page_size": page_size}
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "runs"):
            return {"items": [], "total": 0, "page": page, "page_size": page_size}
        total = int(conn.execute("SELECT COUNT(*) AS c FROM runs;").fetchone()["c"])
        offset = (page - 1) * page_size
        rows = conn.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ? OFFSET ?;",
            (page_size, offset),
        ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["params"] = _safe_json_loads(r["params_json"])
            items.append(d)
        return {"items": items, "total": total, "page": page, "page_size": page_size}


def get_run_detail(db_path: Path, run_id: int) -> dict[str, Any] | None:
    if not db_path.is_file():
        return None
    with connection_context(db_path) as conn:
        if not _table_exists(conn, "runs"):
            return None
        row = conn.execute("SELECT * FROM runs WHERE id = ?;", (run_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["params"] = _safe_json_loads(row["params_json"])
        d["audit_logs"] = [
            dict(a)
            for a in conn.execute(
                "SELECT * FROM audit_logs WHERE run_id = ? ORDER BY id ASC;", (run_id,)
            ).fetchall()
        ]
        return d


def build_leads_csv_string(db_path: Path) -> str:
    """Build formula-injection safe CSV of verified/ranked leads."""
    buf = io.StringIO()
    fieldnames = [
        "company_id",
        "company_name",
        "domain",
        "india_city",
        "lead_score",
        "priority",
        "score_breakdown",
        "trigger_summary",
        "event_date",
        "trigger_source_url",
        "evidence_quote",
        "verification_status",
        "contact_name",
        "contact_title",
        "contact_confidence",
        "contact_source_url",
        "why_now",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    if not db_path.is_file():
        return buf.getvalue()

    with connection_context(db_path) as conn:
        if not _table_exists(conn, "companies"):
            return buf.getvalue()
        rows = list_companies(db_path, sort_by="score", sort_dir="desc", page=1, page_size=500)["items"]
        has_scores = _table_exists(conn, "company_scores")
        for r in rows:
            if r["verification_status"] != "verified":
                continue
            trig_row = conn.execute(
                "SELECT evidence_quote FROM triggers WHERE id = ?;", (r["trigger_id"],)
            ).fetchone() if r["trigger_id"] else None
            score_row = (
                conn.execute(
                    "SELECT score_breakdown_json FROM company_scores WHERE company_id = ?;",
                    (r["id"],),
                ).fetchone()
                if has_scores
                else None
            )
            writer.writerow(
                {
                    "company_id": sanitize_csv_cell(r["id"]),
                    "company_name": sanitize_csv_cell(r["name"]),
                    "domain": sanitize_csv_cell(r["domain"]),
                    "india_city": sanitize_csv_cell(r["india_city"]),
                    "lead_score": sanitize_csv_cell(r["score"]),
                    "priority": sanitize_csv_cell(r["priority"]),
                    "score_breakdown": sanitize_csv_cell(
                        score_row["score_breakdown_json"] if score_row else "{}"
                    ),
                    "trigger_summary": sanitize_csv_cell(r["trigger_summary"]),
                    "event_date": sanitize_csv_cell(r["event_date"]),
                    "trigger_source_url": sanitize_csv_cell(r["source_url"]),
                    "evidence_quote": sanitize_csv_cell(
                        trig_row["evidence_quote"] if trig_row else ""
                    ),
                    "verification_status": sanitize_csv_cell(r["verification_status"]),
                    "contact_name": sanitize_csv_cell(r["contact_name"] or "(not_found)"),
                    "contact_title": sanitize_csv_cell(r["contact_title"]),
                    "contact_confidence": sanitize_csv_cell(r["contact_confidence"]),
                    "contact_source_url": sanitize_csv_cell(r["contact_source_url"]),
                    "why_now": sanitize_csv_cell(r["why_now"]),
                }
            )
    return buf.getvalue()


def get_settings_status(db_path: Path, settings: Settings) -> dict[str, Any]:
    """Return non-sensitive runtime configuration and health status (never exposes API key)."""
    healthy, schema_version, _ = check_db_health(db_path)
    return {
        "app_env": settings.app_env,
        "app_host": settings.app_host,
        "app_port": settings.app_port,
        "app_version": "0.6.0",
        "research_timezone": settings.research_timezone,
        "window_days": settings.window_days,
        "max_companies": settings.max_companies,
        "max_candidates": settings.max_candidates,
        "max_web_searches": settings.max_web_searches,
        "max_api_requests": settings.max_api_requests,
        "max_output_tokens": settings.max_output_tokens,
        "request_timeout": settings.request_timeout,
        "max_retries": settings.max_retries,
        "contact_max_searches_per_company": settings.contact_max_searches_per_company,
        "contact_recency_days": settings.contact_recency_days,
        "target_cities": list(settings.target_cities),
        "ai_provider": settings.active_ai_provider(),
        "active_model": settings.active_model_name() or None,
        "anthropic_model": settings.anthropic_model or None,
        "gemini_api_key_configured": bool(settings.gemini_api_key.get_secret_value().strip()),
        "gemini_model": settings.gemini_model or None,
        "api_key_configured": bool(
            settings.anthropic_api_key.get_secret_value().strip()
            or settings.gemini_api_key.get_secret_value().strip()
        ),
        "has_ai_credentials": settings.has_ai_credentials(),
        "database_health": "ok" if healthy else "error",
        "schema_version": schema_version,
        "auth_limitation": "Local single-user workspace (127.0.0.1 only; no multi-user auth). Do not expose publicly.",
    }


def _get_primary_trigger_for_company(conn: sqlite3.Connection, company_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT id, summary, event_date, source_url, verification_status, verify_notes
        FROM triggers
        WHERE company_id = ?
        ORDER BY
            CASE verification_status WHEN 'verified' THEN 4 WHEN 'needs_review' THEN 3 WHEN 'pending' THEN 2 ELSE 1 END DESC,
            COALESCE(event_date, '') DESC,
            id ASC
        LIMIT 1;
        """,
        (company_id,),
    ).fetchone()
    return dict(row) if row else None


def _get_primary_contact_for_company(conn: sqlite3.Connection, company_id: int) -> dict[str, Any] | None:
    row = conn.execute(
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
        (company_id,),
    ).fetchone()
    return dict(row) if row else None


def _extract_source_origin(verify_notes: str | None) -> str:
    parsed = _safe_json_loads(verify_notes)
    if parsed.get("source_origin"):
        return str(parsed["source_origin"])
    prov = parsed.get("discovery_provenance")
    if isinstance(prov, dict) and prov.get("source_origin"):
        return str(prov["source_origin"])
    return "claude_api"


def _matches_company_filters(
    item: dict[str, Any],
    *,
    q: str | None,
    city: str | None,
    min_score: int | None,
    priority: str | None,
    verification_status: str | None,
    contact_confidence: str | None,
) -> bool:
    if q:
        ql = q.strip().lower()
        hay = f"{item['name']} {item['domain']} {item.get('trigger_summary') or ''} {item.get('contact_name') or ''}".lower()
        if ql not in hay:
            return False
    if city:
        if normalize_city(city).lower() != normalize_city(str(item.get("india_city") or "")).lower():
            return False
    if min_score is not None and int(item["score"]) < min_score:
        return False
    if priority and str(item["priority"]).lower() != priority.strip().lower():
        return False
    if verification_status and str(item["verification_status"]).lower() != verification_status.strip().lower():
        return False
    if contact_confidence and str(item["contact_confidence"]).lower() != contact_confidence.strip().lower():
        return False
    return True
