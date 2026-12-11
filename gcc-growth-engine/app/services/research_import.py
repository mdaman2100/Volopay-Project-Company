"""Safe structured JSON import fallback for Claude-assisted or manual GCC research."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from pydantic import Field, ValidationError

from app.config import Settings
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.schemas import ContactCandidateInput, DiscoveryCandidate, RunStatus, StrictBaseModel
from app.services.claude_client import normalize_url_for_matching
from app.services.contact_discovery import _extract_parent_company, _persist_company_contacts
from app.services.contact_verification import make_not_found_contact, verify_contact_candidate
from app.services.discovery import (
    clean_safe_url,
    is_non_company_domain,
    is_parent_subsidiary_ambiguous,
    normalize_company_name,
)
from app.services.query_builder import calculate_date_window
from app.services.source_fetcher import SourceFetcher

ALLOWED_IMPORT_ORIGINS = frozenset({"manual_import", "claude_assisted_import"})


class ManualImportRequest(StrictBaseModel):
    """Validated JSON import payload requiring explicit confirmation to commit."""

    source_origin: Literal["manual_import", "claude_assisted_import"] = "claude_assisted_import"
    research_date: date | None = None
    confirm: bool = False
    candidates: list[dict[str, Any]] = Field(min_length=1, max_length=50)


@dataclass
class ImportPreviewItem:
    index: int
    company: str
    domain: str
    india_city: str
    event_date: str | None
    source_url: str
    status: str  # accepted | duplicate | rejected
    reason: str | None = None
    review_flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "company": self.company,
            "domain": self.domain,
            "india_city": self.india_city,
            "event_date": self.event_date,
            "source_url": self.source_url,
            "status": self.status,
            "reason": self.reason,
            "review_flags": self.review_flags,
        }


@dataclass
class ManualImportResult:
    committed: bool
    source_origin: str
    run_id: int | None
    total_submitted: int
    accepted_count: int
    duplicate_count: int
    rejected_count: int
    items: list[ImportPreviewItem]

    def to_dict(self) -> dict[str, Any]:
        return {
            "committed": self.committed,
            "source_origin": self.source_origin,
            "run_id": self.run_id,
            "total_submitted": self.total_submitted,
            "accepted_count": self.accepted_count,
            "duplicate_count": self.duplicate_count,
            "rejected_count": self.rejected_count,
            "items": [i.to_dict() for i in self.items],
        }


def get_import_template() -> dict[str, Any]:
    """Return a clean JSON template and instructions for manual/Claude-assisted import."""
    return {
        "instructions": (
            "Research real Indian GCC announcements within the last 60 days using verified public sources. "
            "Replace placeholders below with real data. Never include scores, verification_status, or fake URLs. "
            "All imported triggers remain pending until Phase 3 independent source verification."
        ),
        "template": {
            "source_origin": "claude_assisted_import",
            "research_date": date.today().isoformat(),
            "confirm": False,
            "candidates": [
                {
                    "company": "Example Global Corp",
                    "domain": "exampleglobal.com",
                    "india_city": "Bengaluru",
                    "what_happened": "Announced new Bengaluru Global Capability Centre focused on product engineering.",
                    "event_date": "2026-11-20",
                    "source_url": "https://exampleglobal.com/press/bengaluru-gcc",
                    "evidence_quote": "Example Global Corp announced its new Bengaluru capability centre.",
                    "trigger_type": "new_gcc",
                    "hq_country": "United States",
                    "industry": "Enterprise Software",
                    "publication_date": "2026-11-21",
                    "source_type": "official_press_release",
                    "parent_company": None,
                }
            ],
        },
    }


def process_manual_import(
    settings: Settings, payload: ManualImportRequest
) -> ManualImportResult:
    """Validate, preview, and (when confirm=True) persist imported GCC candidates as pending."""
    if payload.source_origin not in ALLOWED_IMPORT_ORIGINS:
        raise ValueError("Unsupported source_origin")

    date_window = calculate_date_window(
        settings.window_days,
        reference_date=payload.research_date,
        timezone_name=settings.research_timezone,
    )
    items_out: list[ImportPreviewItem] = []
    valid_to_commit: list[tuple[DiscoveryCandidate, str, list[str]]] = []
    seen_keys: set[tuple[str, str]] = set()
    accepted_cnt = 0
    dup_cnt = 0
    rej_cnt = 0

    existing_trigger_keys: set[tuple[str, str]] = set()
    if settings.database_path.is_file():
        with connection_context(settings.database_path) as conn:
            has_tables = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'triggers';"
            ).fetchone()
            if has_tables is not None:
                for r in conn.execute(
                    "SELECT c.domain, t.source_url FROM triggers t JOIN companies c ON c.id = t.company_id;"
                ).fetchall():
                    try:
                        existing_trigger_keys.add(
                            (str(r["domain"]), normalize_url_for_matching(str(r["source_url"])))
                        )
                    except ValueError:
                        pass

    for idx, raw_item in enumerate(payload.candidates):
        if not isinstance(raw_item, dict):
            rej_cnt += 1
            items_out.append(
                ImportPreviewItem(
                    index=idx,
                    company="(invalid)",
                    domain="",
                    india_city="",
                    event_date=None,
                    source_url="",
                    status="rejected",
                    reason="Candidate must be a JSON object",
                )
            )
            continue

        # Reject attempts to import pre-verified status, scores, or approval flags
        forbidden_keys = {"verification_status", "score", "approved", "status"} & set(raw_item.keys())
        if forbidden_keys:
            rej_cnt += 1
            items_out.append(
                ImportPreviewItem(
                    index=idx,
                    company=str(raw_item.get("company") or ""),
                    domain=str(raw_item.get("domain") or ""),
                    india_city=str(raw_item.get("india_city") or ""),
                    event_date=str(raw_item.get("event_date")) if raw_item.get("event_date") else None,
                    source_url=str(raw_item.get("source_url") or ""),
                    status="rejected",
                    reason=f"Imported records cannot set protected fields: {', '.join(sorted(forbidden_keys))}",
                )
            )
            continue

        prepared = dict(raw_item)
        if isinstance(prepared.get("company"), str):
            prepared["company"] = normalize_company_name(prepared["company"])
        if isinstance(prepared.get("source_url"), str) and prepared["source_url"].strip():
            try:
                prepared["source_url"] = clean_safe_url(prepared["source_url"])
            except ValueError:
                pass

        try:
            cand = DiscoveryCandidate(**prepared)
        except ValidationError as exc:
            rej_cnt += 1
            items_out.append(
                ImportPreviewItem(
                    index=idx,
                    company=str(raw_item.get("company") or ""),
                    domain=str(raw_item.get("domain") or ""),
                    india_city=str(raw_item.get("india_city") or ""),
                    event_date=str(raw_item.get("event_date")) if raw_item.get("event_date") else None,
                    source_url=str(raw_item.get("source_url") or ""),
                    status="rejected",
                    reason=f"schema_validation_failed: {exc.errors()[0]['msg']}",
                )
            )
            continue

        if is_non_company_domain(cand.domain):
            rej_cnt += 1
            items_out.append(
                ImportPreviewItem(
                    index=idx,
                    company=cand.company,
                    domain=cand.domain,
                    india_city=cand.india_city,
                    event_date=cand.event_date.isoformat() if cand.event_date else None,
                    source_url=cand.source_url,
                    status="rejected",
                    reason=f"non_company_domain: {cand.domain}",
                )
            )
            continue

        if cand.event_date is not None and not (
            date_window.start_date <= cand.event_date <= date_window.end_date
        ):
            rej_cnt += 1
            items_out.append(
                ImportPreviewItem(
                    index=idx,
                    company=cand.company,
                    domain=cand.domain,
                    india_city=cand.india_city,
                    event_date=cand.event_date.isoformat(),
                    source_url=cand.source_url,
                    status="rejected",
                    reason=f"event_date_outside_window ({date_window.start_date}..{date_window.end_date})",
                )
            )
            continue

        norm_url = normalize_url_for_matching(cand.source_url)
        key = (cand.domain, norm_url)
        if key in seen_keys or key in existing_trigger_keys:
            dup_cnt += 1
            items_out.append(
                ImportPreviewItem(
                    index=idx,
                    company=cand.company,
                    domain=cand.domain,
                    india_city=cand.india_city,
                    event_date=cand.event_date.isoformat() if cand.event_date else None,
                    source_url=cand.source_url,
                    status="duplicate",
                    reason="Already exists in database or import batch",
                )
            )
            continue

        seen_keys.add(key)
        flags: list[str] = []
        if cand.event_date is None:
            flags.append("missing_event_date")
        if is_parent_subsidiary_ambiguous(cand):
            flags.append("ambiguous_parent_subsidiary")

        accepted_cnt += 1
        valid_to_commit.append((cand, norm_url, flags))
        items_out.append(
            ImportPreviewItem(
                index=idx,
                company=cand.company,
                domain=cand.domain,
                india_city=cand.india_city,
                event_date=cand.event_date.isoformat() if cand.event_date else None,
                source_url=cand.source_url,
                status="accepted",
                review_flags=flags,
            )
        )

    if not payload.confirm:
        return ManualImportResult(
            committed=False,
            source_origin=payload.source_origin,
            run_id=None,
            total_submitted=len(payload.candidates),
            accepted_count=accepted_cnt,
            duplicate_count=dup_cnt,
            rejected_count=rej_cnt,
            items=items_out,
        )

    init_db(settings.database_path)
    now = utc_now_iso()
    run_params = {
        "phase": "phase-6-manual-import",
        "source_origin": payload.source_origin,
        "research_timezone": settings.research_timezone,
        "date_window": date_window.model_dump(mode="json"),
        "submitted": len(payload.candidates),
        "accepted": accepted_cnt,
        "duplicate": dup_cnt,
        "rejected": rej_cnt,
    }

    with connection_context(settings.database_path) as conn:
        with transaction(conn):
            run_id = int(
                conn.execute(
                    """
                    INSERT INTO runs (
                        started_at, finished_at, status, params_json, found, verified, rejected
                    ) VALUES (?, ?, ?, ?, ?, 0, ?);
                    """,
                    (
                        now,
                        now,
                        RunStatus.COMPLETED.value,
                        json.dumps(run_params),
                        accepted_cnt,
                        rej_cnt,
                    ),
                ).lastrowid
            )

            for cand, _norm_url, flags in valid_to_commit:
                row = conn.execute(
                    "SELECT id FROM companies WHERE domain = ?;", (cand.domain,)
                ).fetchone()
                if row is None:
                    company_id = int(
                        conn.execute(
                            """
                            INSERT INTO companies (
                                name, domain, hq_country, india_city, industry, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                cand.company,
                                cand.domain,
                                cand.hq_country,
                                cand.india_city,
                                cand.industry,
                                now,
                                now,
                            ),
                        ).lastrowid
                    )
                else:
                    company_id = int(row["id"])

                provenance = {
                    "phase": "phase-6-manual-import",
                    "source_origin": payload.source_origin,
                    "imported_at": now,
                    "research_date": (
                        payload.research_date.isoformat()
                        if payload.research_date
                        else date_window.end_date.isoformat()
                    ),
                    "review_flags": flags,
                    "publication_date": (
                        cand.publication_date.isoformat() if cand.publication_date else None
                    ),
                    "source_type": cand.source_type,
                    "parent_company": cand.parent_company,
                }
                trig_id = int(
                    conn.execute(
                        """
                        INSERT INTO triggers (
                            company_id, run_id, trigger_type, summary, event_date,
                            source_url, evidence_quote, verification_status, verify_notes, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?);
                        """,
                        (
                            company_id,
                            run_id,
                            cand.trigger_type,
                            cand.what_happened,
                            cand.event_date.isoformat() if cand.event_date else None,
                            cand.source_url,
                            cand.evidence_quote,
                            json.dumps(provenance),
                            now,
                        ),
                    ).lastrowid
                )
                conn.execute(
                    """
                    INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
                    VALUES (?, 'trigger', ?, 'manual_import', 'candidate_imported_pending', ?, ?);
                    """,
                    (
                        run_id,
                        trig_id,
                        json.dumps(
                            {
                                "source_origin": payload.source_origin,
                                "domain": cand.domain,
                                "source_url": cand.source_url,
                            }
                        ),
                        now,
                    ),
                )

    return ManualImportResult(
        committed=True,
        source_origin=payload.source_origin,
        run_id=run_id,
        total_submitted=len(payload.candidates),
        accepted_count=accepted_cnt,
        duplicate_count=dup_cnt,
        rejected_count=rej_cnt,
        items=items_out,
    )


class ManualContactImportRequest(StrictBaseModel):
    """Validated Mode B finance-contact import requiring Phase 4 verification."""

    source_origin: Literal["manual_import", "claude_assisted_import"] = "claude_assisted_import"
    confirm: bool = False
    contacts: list[dict[str, Any]] = Field(min_length=1, max_length=50)


def process_manual_contact_import(
    settings: Settings,
    payload: ManualContactImportRequest,
    *,
    fetcher: SourceFetcher | None = None,
) -> dict[str, Any]:
    """Validate and independently verify Mode B contacts for verified companies only."""
    if payload.source_origin not in ALLOWED_IMPORT_ORIGINS:
        raise ValueError("Unsupported source_origin")

    active_fetcher = fetcher or SourceFetcher(settings)
    now = utc_now_iso()
    items_out: list[dict[str, Any]] = []
    accepted_cnt = 0
    rejected_cnt = 0
    verified_buckets: dict[tuple[int, int], list[Any]] = {}

    if not settings.database_path.is_file():
        return {
            "committed": False,
            "source_origin": payload.source_origin,
            "total_submitted": len(payload.contacts),
            "accepted_count": 0,
            "rejected_count": len(payload.contacts),
            "items": [
                {"index": i, "status": "rejected", "reason": "database_not_initialized"}
                for i in range(len(payload.contacts))
            ],
        }

    with connection_context(settings.database_path) as conn:
        verified_rows = conn.execute(
            """
            SELECT c.id AS company_id, c.name AS company_name, c.domain AS domain,
                   t.run_id AS run_id, t.verify_notes AS verify_notes
            FROM companies c
            JOIN triggers t ON t.company_id = c.id
            WHERE t.verification_status = 'verified'
            GROUP BY c.id;
            """
        ).fetchall()
        by_domain = {str(r["domain"]).lower(): r for r in verified_rows}

        for idx, raw_item in enumerate(payload.contacts):
            if not isinstance(raw_item, dict):
                rejected_cnt += 1
                items_out.append({"index": idx, "status": "rejected", "reason": "Contact must be a JSON object"})
                continue

            forbidden = {"review_status", "verified_confidence", "approved"} & set(raw_item.keys())
            if forbidden:
                rejected_cnt += 1
                items_out.append(
                    {
                        "index": idx,
                        "status": "rejected",
                        "reason": f"Protected fields forbidden: {', '.join(sorted(forbidden))}",
                    }
                )
                continue

            domain = str(raw_item.get("company_domain") or raw_item.get("domain") or "").strip().lower()
            comp = by_domain.get(domain)
            if comp is None:
                rejected_cnt += 1
                items_out.append(
                    {
                        "index": idx,
                        "company_domain": domain,
                        "status": "rejected",
                        "reason": "company_not_verified",
                    }
                )
                continue

            cand_dict = {k: v for k, v in raw_item.items() if k not in {"company_domain", "domain"}}
            try:
                cand = ContactCandidateInput(**cand_dict)
            except ValidationError as exc:
                rejected_cnt += 1
                items_out.append(
                    {
                        "index": idx,
                        "company_domain": domain,
                        "status": "rejected",
                        "reason": f"schema_validation_failed: {exc.errors()[0]['msg']}",
                    }
                )
                continue

            parent_co = _extract_parent_company(comp["verify_notes"])
            v_res = verify_contact_candidate(
                candidate=cand,
                company_name=str(comp["company_name"]),
                company_domain=domain,
                parent_company=parent_co,
                fetcher=active_fetcher,
            )
            if not v_res.accepted:
                rejected_cnt += 1
                items_out.append(
                    {
                        "index": idx,
                        "company_domain": domain,
                        "full_name": cand.full_name,
                        "status": "rejected",
                        "reason": ", ".join(v_res.reason_codes),
                    }
                )
                continue

            accepted_cnt += 1
            key = (int(comp["company_id"]), int(comp["run_id"]))
            verified_buckets.setdefault(key, []).append(v_res)
            items_out.append(
                {
                    "index": idx,
                    "company_domain": domain,
                    "full_name": v_res.full_name,
                    "title": v_res.title,
                    "verified_confidence": v_res.verified_confidence.value,
                    "status": "accepted",
                    "reason_codes": v_res.reason_codes,
                }
            )

        if payload.confirm and verified_buckets:
            init_db(settings.database_path)
            for (cid, rid), pool in verified_buckets.items():
                selected_id, _ = _persist_company_contacts(
                    conn=conn,
                    company_id=cid,
                    run_id=rid,
                    candidates=pool or [make_not_found_contact()],
                )
                with transaction(conn):
                    conn.execute(
                        """
                        INSERT INTO audit_logs (run_id, entity_type, entity_id, stage, action, reason, created_at)
                        VALUES (?, 'contact', ?, 'manual_contact_import', 'contact_verified_imported', ?, ?);
                        """,
                        (rid, selected_id, payload.source_origin, now),
                    )

    return {
        "committed": bool(payload.confirm),
        "source_origin": payload.source_origin,
        "total_submitted": len(payload.contacts),
        "accepted_count": accepted_cnt,
        "rejected_count": rejected_cnt,
        "items": items_out,
    }
