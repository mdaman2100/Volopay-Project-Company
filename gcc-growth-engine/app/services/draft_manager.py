"""Versioned draft persistence, human review lifecycle, and approval invalidation."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.schemas import (
    Channel,
    DraftKind,
    DraftLifecycleStatus,
    DraftStatus,
    FactCheckStatus,
    LinkedInSubtype,
)
from app.services.fact_checker import FactCheckResult, fact_check_draft
from app.services.outreach_context import (
    OutreachContext,
    SelectedLead,
    build_outreach_context,
    select_qualified_leads,
)
from app.services.product_knowledge import ProductKnowledgeRegistry


def compute_content_hash(subject: str | None, body: str) -> str:
    """Return a stable SHA-256 hash of normalized draft subject and body."""
    payload = json.dumps(
        {"subject": (subject or "").strip(), "body": body.strip()},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def save_new_draft_version(
    conn: sqlite3.Connection,
    *,
    context: OutreachContext,
    channel: Channel,
    draft_type: DraftKind,
    linkedin_subtype: LinkedInSubtype | None,
    subject: str | None,
    body: str,
    cta: str,
    personalization_reason: str,
    fact_check: FactCheckResult,
    prompt_version: str,
    model_id: str,
    parent_draft_id: int | None = None,
    relative_timing_days: int | None = None,
    supersede_draft_id: int | None = None,
    audit_action: str = "draft_generated",
) -> int:
    """Persist a new draft version in drafts + draft_metadata while preserving old versions."""
    now = utc_now_iso()
    content_hash = compute_content_hash(subject, body)
    lifecycle = (
        DraftLifecycleStatus.NEEDS_REVIEW
        if fact_check.status != FactCheckStatus.PASSED
        else DraftLifecycleStatus.GENERATED
    )

    with transaction(conn):
        version = 1
        if supersede_draft_id is not None:
            prev = conn.execute(
                "SELECT version FROM draft_metadata WHERE draft_id = ?;",
                (supersede_draft_id,),
            ).fetchone()
            if prev is not None:
                version = int(prev["version"]) + 1
            conn.execute(
                "UPDATE draft_metadata SET is_latest = 0, updated_at = ? WHERE draft_id = ?;",
                (now, supersede_draft_id),
            )

        cur = conn.execute(
            """
            INSERT INTO drafts (
                company_id, trigger_id, contact_id, channel, kind,
                subject, body, fact_check_status, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                context.company_id,
                context.trigger_id,
                context.contact_id,
                channel.value,
                draft_type.value,
                subject,
                body,
                fact_check.status.value,
                DraftStatus.DRAFT.value,
                now,
                now,
            ),
        )
        draft_id = int(cur.lastrowid)

        conn.execute(
            """
            INSERT INTO draft_metadata (
                draft_id, parent_draft_id, version, is_latest, lifecycle_status,
                linkedin_subtype, relative_timing_days, content_hash, context_hash,
                evidence_snapshot_json, fact_check_details_json, prompt_version,
                model_id, cta, personalization_reason, updated_at
            ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                draft_id,
                parent_draft_id,
                version,
                lifecycle.value,
                linkedin_subtype.value if linkedin_subtype else None,
                relative_timing_days,
                content_hash,
                context.context_hash,
                json.dumps(context.to_snapshot()),
                json.dumps(fact_check.to_dict()),
                prompt_version,
                model_id,
                cta,
                personalization_reason,
                now,
            ),
        )

        conn.execute(
            """
            INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
            VALUES (NULL, 'draft', ?, 'outreach', ?, ?, ?);
            """,
            (
                draft_id,
                audit_action,
                json.dumps(
                    {
                        "company_id": context.company_id,
                        "channel": channel.value,
                        "draft_type": draft_type.value,
                        "version": version,
                        "fact_check_status": fact_check.status.value,
                        "lifecycle_status": lifecycle.value,
                    }
                ),
                now,
            ),
        )
        return draft_id


def edit_draft(
    settings: Settings,
    *,
    draft_id: int,
    body: str,
    subject: str | None = None,
    reason: str = "manual_edit",
    registry: ProductKnowledgeRegistry | None = None,
) -> dict[str, Any]:
    """Create a new versioned draft from manual edits and invalidate any prior approval."""
    init_db(settings.database_path)
    reg = registry or ProductKnowledgeRegistry.load()

    with connection_context(settings.database_path) as conn:
        row = _load_draft_row(conn, draft_id)
        if row is None:
            raise ValueError(f"Draft #{draft_id} not found")

        channel = Channel(str(row["channel"]))
        draft_type = DraftKind(str(row["kind"]))
        subtype = (
            LinkedInSubtype(str(row["linkedin_subtype"]))
            if row["linkedin_subtype"]
            else None
        )
        new_subject = subject if subject is not None else row["subject"]
        if channel == Channel.LINKEDIN:
            new_subject = None

        context = _rebuild_context_for_draft(conn, settings, row, reg)
        evidence_ids = _extract_evidence_ids_from_snapshot(row["evidence_snapshot_json"])
        fc = fact_check_draft(
            subject=new_subject,
            body=body,
            channel=channel,
            draft_type=draft_type,
            linkedin_subtype=subtype,
            evidence_ids=evidence_ids,
            context=context,
            registry=reg,
        )

        new_id = save_new_draft_version(
            conn,
            context=context,
            channel=channel,
            draft_type=draft_type,
            linkedin_subtype=subtype,
            subject=new_subject,
            body=body,
            cta=str(row["cta"] or "Manual edit CTA"),
            personalization_reason=f"Manual edit ({reason})",
            fact_check=fc,
            prompt_version=str(row["prompt_version"] or "manual"),
            model_id="human_editor",
            parent_draft_id=row["parent_draft_id"] or draft_id,
            relative_timing_days=row["relative_timing_days"],
            supersede_draft_id=draft_id,
            audit_action="draft_edited_approval_invalidated",
        )
        return {"draft_id": new_id, "previous_draft_id": draft_id, "fact_check": fc.to_dict()}


def recheck_draft(
    settings: Settings,
    *,
    draft_id: int,
    registry: ProductKnowledgeRegistry | None = None,
) -> dict[str, Any]:
    """Re-run deterministic fact checks and invalidate approval if evidence or checks fail."""
    init_db(settings.database_path)
    reg = registry or ProductKnowledgeRegistry.load()

    with connection_context(settings.database_path) as conn:
        row = _load_draft_row(conn, draft_id)
        if row is None:
            raise ValueError(f"Draft #{draft_id} not found")

        context = _rebuild_context_for_draft(conn, settings, row, reg)
        evidence_ids = _extract_evidence_ids_from_snapshot(row["evidence_snapshot_json"])
        subtype = (
            LinkedInSubtype(str(row["linkedin_subtype"]))
            if row["linkedin_subtype"]
            else None
        )
        fc = fact_check_draft(
            subject=row["subject"],
            body=str(row["body"]),
            channel=Channel(str(row["channel"])),
            draft_type=DraftKind(str(row["kind"])),
            linkedin_subtype=subtype,
            evidence_ids=evidence_ids,
            context=context,
            registry=reg,
        )

        evidence_changed = str(row["context_hash"] or "") != context.context_hash
        was_approved = str(row["lifecycle_status"]) == DraftLifecycleStatus.APPROVED.value
        new_status = DraftStatus(str(row["status"]))
        new_lifecycle = DraftLifecycleStatus(str(row["lifecycle_status"]))

        if fc.status == FactCheckStatus.FAILED or evidence_changed:
            new_status = DraftStatus.DRAFT
            new_lifecycle = DraftLifecycleStatus.NEEDS_REVIEW
        elif was_approved:
            new_status = DraftStatus.APPROVED
            new_lifecycle = DraftLifecycleStatus.APPROVED

        now = utc_now_iso()
        with transaction(conn):
            conn.execute(
                """
                UPDATE drafts
                SET fact_check_status = ?, status = ?, updated_at = ?
                WHERE id = ?;
                """,
                (fc.status.value, new_status.value, now, draft_id),
            )
            conn.execute(
                """
                UPDATE draft_metadata
                SET lifecycle_status = ?,
                    context_hash = ?,
                    evidence_snapshot_json = ?,
                    fact_check_details_json = ?,
                    updated_at = ?
                WHERE draft_id = ?;
                """,
                (
                    new_lifecycle.value,
                    context.context_hash,
                    json.dumps(context.to_snapshot()),
                    json.dumps(fc.to_dict()),
                    now,
                    draft_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
                VALUES (NULL, 'draft', ?, 'outreach', 'draft_rechecked', ?, ?);
                """,
                (
                    draft_id,
                    json.dumps(
                        {
                            "fact_check_status": fc.status.value,
                            "evidence_changed": evidence_changed,
                            "lifecycle_status": new_lifecycle.value,
                        }
                    ),
                    now,
                ),
            )

        return {
            "draft_id": draft_id,
            "fact_check": fc.to_dict(),
            "evidence_changed": evidence_changed,
            "lifecycle_status": new_lifecycle.value,
        }


def approve_draft(
    settings: Settings,
    *,
    draft_id: int,
    reason: str = "Human reviewed and approved",
    registry: ProductKnowledgeRegistry | None = None,
) -> dict[str, Any]:
    """Explicitly approve a draft only after passing mandatory fact checks and hash verification."""
    if not reason.strip():
        raise ValueError("Approval requires a non-empty reason")
    init_db(settings.database_path)
    reg = registry or ProductKnowledgeRegistry.load()

    with connection_context(settings.database_path) as conn:
        row = _load_draft_row(conn, draft_id)
        if row is None:
            raise ValueError(f"Draft #{draft_id} not found")
        if str(row["lifecycle_status"]) == DraftLifecycleStatus.REJECTED.value:
            raise ValueError(f"Rejected draft #{draft_id} cannot be approved directly")
        if str(row["fact_check_status"]) == FactCheckStatus.FAILED.value:
            raise ValueError(
                f"Draft #{draft_id} failed mandatory fact checks and cannot be approved"
            )

        context = _rebuild_context_for_draft(conn, settings, row, reg)
        if str(row["context_hash"] or "") != context.context_hash:
            raise ValueError(
                f"Underlying evidence changed for draft #{draft_id}; run recheck before approving"
            )

        now = utc_now_iso()
        with transaction(conn):
            conn.execute(
                "UPDATE drafts SET status = 'approved', updated_at = ? WHERE id = ?;",
                (now, draft_id),
            )
            conn.execute(
                """
                UPDATE draft_metadata
                SET lifecycle_status = 'approved',
                    review_reason = ?,
                    reviewed_at = ?,
                    updated_at = ?
                WHERE draft_id = ?;
                """,
                (reason.strip(), now, now, draft_id),
            )
            conn.execute(
                """
                INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
                VALUES (NULL, 'draft', ?, 'outreach', 'draft_approved', ?, ?);
                """,
                (draft_id, reason.strip(), now),
            )
        return {"draft_id": draft_id, "status": "approved", "lifecycle_status": "approved"}


def reject_draft(
    settings: Settings,
    *,
    draft_id: int,
    reason: str,
) -> dict[str, Any]:
    """Reject a draft with an explicit auditable reason."""
    if not reason.strip():
        raise ValueError("Rejection requires a non-empty reason")
    init_db(settings.database_path)

    with connection_context(settings.database_path) as conn:
        row = _load_draft_row(conn, draft_id)
        if row is None:
            raise ValueError(f"Draft #{draft_id} not found")

        now = utc_now_iso()
        with transaction(conn):
            conn.execute(
                "UPDATE drafts SET status = 'draft', updated_at = ? WHERE id = ?;",
                (now, draft_id),
            )
            conn.execute(
                """
                UPDATE draft_metadata
                SET lifecycle_status = 'rejected',
                    review_reason = ?,
                    reviewed_at = ?,
                    updated_at = ?
                WHERE draft_id = ?;
                """,
                (reason.strip(), now, now, draft_id),
            )
            conn.execute(
                """
                INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
                VALUES (NULL, 'draft', ?, 'outreach', 'draft_rejected', ?, ?);
                """,
                (draft_id, reason.strip(), now),
            )
        return {"draft_id": draft_id, "status": "draft", "lifecycle_status": "rejected"}


def _load_draft_row(conn: sqlite3.Connection, draft_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT d.*, dm.parent_draft_id, dm.version, dm.is_latest, dm.lifecycle_status,
               dm.linkedin_subtype, dm.relative_timing_days, dm.content_hash, dm.context_hash,
               dm.evidence_snapshot_json, dm.fact_check_details_json, dm.prompt_version,
               dm.model_id, dm.cta, dm.personalization_reason
        FROM drafts d
        JOIN draft_metadata dm ON dm.draft_id = d.id
        WHERE d.id = ?;
        """,
        (draft_id,),
    ).fetchone()


def _extract_evidence_ids_from_snapshot(snapshot_json: str | None) -> list[str]:
    if not snapshot_json:
        return ["E1", "E2"]
    try:
        data = json.loads(snapshot_json)
        if isinstance(data, dict) and isinstance(data.get("evidence_ids"), list):
            return [str(x) for x in data["evidence_ids"]]
    except json.JSONDecodeError:
        pass
    return ["E1", "E2"]


def _rebuild_context_for_draft(
    conn: sqlite3.Connection,
    settings: Settings,
    row: sqlite3.Row,
    registry: ProductKnowledgeRegistry,
) -> OutreachContext:
    sel = select_qualified_leads(
        conn, settings, company_id=int(row["company_id"]), limit=1
    )
    if sel.leads:
        lead: SelectedLead = sel.leads[0]
    else:
        # Fallback if trigger aged out since initial generation
        comp = conn.execute(
            "SELECT id, name, domain, hq_country, india_city, why_now FROM companies WHERE id = ?;",
            (int(row["company_id"]),),
        ).fetchone()
        trig = conn.execute(
            "SELECT id, trigger_type, summary, event_date, source_url, verify_notes FROM triggers WHERE id = ?;",
            (int(row["trigger_id"]),),
        ).fetchone()
        contact = (
            conn.execute(
                "SELECT id, full_name, title, source_url, confidence FROM contacts WHERE id = ?;",
                (int(row["contact_id"]),),
            ).fetchone()
            if row["contact_id"] is not None
            else None
        )
        lead = SelectedLead(
            company_id=int(comp["id"]),
            company_name=str(comp["name"]),
            company_domain=str(comp["domain"]),
            india_city=comp["india_city"],
            hq_country=comp["hq_country"],
            trigger_id=int(trig["id"]),
            trigger_type=str(trig["trigger_type"]),
            trigger_summary=str(trig["summary"]),
            event_date=str(trig["event_date"] or ""),
            trigger_source_url=str(trig["source_url"]),
            evidence_excerpt="",
            contact_id=int(contact["id"]) if contact else None,
            contact_name=contact["full_name"] if contact else None,
            contact_title=str(contact["title"]) if contact else "Finance Head (India)",
            contact_confidence=str(contact["confidence"]) if contact else "not_found",
            contact_source_url=contact["source_url"] if contact else None,
            why_now=str(comp["why_now"] or ""),
            score=0,
            assigned_channel=Channel(str(row["channel"])),
        )

    return build_outreach_context(
        lead,
        registry=registry,
        channel=Channel(str(row["channel"])),
        draft_type=DraftKind(str(row["kind"])),
        parent_draft_id=row["parent_draft_id"],
    )
