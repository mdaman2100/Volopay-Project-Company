"""CSV (formula-injection safe) and Markdown exporters for Phase 5 outreach drafts."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import BASE_DIR, Settings
from app.db import connection_context

DEFAULT_EXPORTS_DIR = BASE_DIR / "data" / "exports"
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@dataclass
class ExportResult:
    """Summary of exported CSV and Markdown files."""

    csv_path: Path
    markdown_path: Path
    row_count: int
    include_unapproved: bool


def sanitize_csv_cell(value: object) -> str:
    """Neutralize spreadsheet formula injection by prefixing risky cells with a single quote."""
    if value is None:
        return ""
    text = str(value)
    stripped = text.lstrip()
    if text.startswith(_FORMULA_PREFIXES) or stripped.startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


def export_outreach_drafts(
    settings: Settings,
    *,
    export_dir: Path | None = None,
    include_unapproved: bool = False,
) -> ExportResult:
    """Export approved (or explicitly labeled unapproved review) drafts to CSV and Markdown."""
    target_dir = export_dir or DEFAULT_EXPORTS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = "review" if include_unapproved else "approved"
    csv_path = target_dir / f"outreach_{suffix}_{stamp}.csv"
    md_path = target_dir / f"outreach_{suffix}_{stamp}.md"

    rows: list[dict[str, Any]] = []
    if settings.database_path.is_file():
        with connection_context(settings.database_path) as conn:
            has_tables = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'draft_metadata';"
            ).fetchone()
            if has_tables is not None:
                filter_sql = (
                    "WHERE dm.is_latest = 1 AND dm.lifecycle_status != 'rejected'"
                    if include_unapproved
                    else "WHERE dm.is_latest = 1 AND d.status = 'approved' AND dm.lifecycle_status = 'approved'"
                )
                db_rows = conn.execute(
                    f"""
                    SELECT
                        d.id AS draft_id,
                        c.name AS company_name,
                        c.domain AS company_domain,
                        c.india_city AS india_city,
                        ct.full_name AS contact_name,
                        ct.title AS contact_title,
                        ct.source_url AS contact_source_url,
                        t.summary AS trigger_summary,
                        t.event_date AS event_date,
                        t.source_url AS trigger_source_url,
                        d.channel AS channel,
                        d.kind AS draft_type,
                        dm.linkedin_subtype AS linkedin_subtype,
                        dm.relative_timing_days AS relative_timing_days,
                        d.subject AS subject,
                        d.body AS body,
                        dm.evidence_snapshot_json AS evidence_snapshot_json,
                        d.fact_check_status AS fact_check_status,
                        d.status AS approval_status,
                        dm.lifecycle_status AS lifecycle_status,
                        dm.version AS version
                    FROM drafts d
                    JOIN draft_metadata dm ON dm.draft_id = d.id
                    JOIN companies c ON c.id = d.company_id
                    JOIN triggers t ON t.id = d.trigger_id
                    LEFT JOIN contacts ct ON ct.id = d.contact_id
                    {filter_sql}
                    ORDER BY c.score DESC, d.id ASC;
                    """
                ).fetchall()
                rows = [dict(r) for r in db_rows]

    fieldnames = [
        "draft_id",
        "company_name",
        "company_domain",
        "india_city",
        "contact_name",
        "contact_title",
        "contact_source_url",
        "trigger_summary",
        "event_date",
        "trigger_source_url",
        "channel",
        "draft_type",
        "linkedin_subtype",
        "relative_timing_days",
        "subject",
        "body",
        "evidence_references",
        "fact_check_status",
        "approval_status",
        "lifecycle_status",
        "version",
    ]

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            ev_refs = _format_evidence_refs(r.get("evidence_snapshot_json"))
            approval_label = (
                "APPROVED"
                if r["lifecycle_status"] == "approved"
                else f"UNAPPROVED ({str(r['lifecycle_status']).upper()}) - DO NOT SEND"
            )
            writer.writerow(
                {
                    "draft_id": sanitize_csv_cell(r["draft_id"]),
                    "company_name": sanitize_csv_cell(r["company_name"]),
                    "company_domain": sanitize_csv_cell(r["company_domain"]),
                    "india_city": sanitize_csv_cell(r["india_city"]),
                    "contact_name": sanitize_csv_cell(r["contact_name"] or "(role-only)"),
                    "contact_title": sanitize_csv_cell(r["contact_title"] or "Finance Head (India)"),
                    "contact_source_url": sanitize_csv_cell(r["contact_source_url"]),
                    "trigger_summary": sanitize_csv_cell(r["trigger_summary"]),
                    "event_date": sanitize_csv_cell(r["event_date"]),
                    "trigger_source_url": sanitize_csv_cell(r["trigger_source_url"]),
                    "channel": sanitize_csv_cell(r["channel"]),
                    "draft_type": sanitize_csv_cell(r["draft_type"]),
                    "linkedin_subtype": sanitize_csv_cell(r["linkedin_subtype"]),
                    "relative_timing_days": sanitize_csv_cell(r["relative_timing_days"]),
                    "subject": sanitize_csv_cell(r["subject"]),
                    "body": sanitize_csv_cell(r["body"]),
                    "evidence_references": sanitize_csv_cell(ev_refs),
                    "fact_check_status": sanitize_csv_cell(r["fact_check_status"]),
                    "approval_status": sanitize_csv_cell(approval_label),
                    "lifecycle_status": sanitize_csv_cell(r["lifecycle_status"]),
                    "version": sanitize_csv_cell(r["version"]),
                }
            )

    md_lines: list[str] = [
        "# Outreach Draft Export",
        "",
        f"- **Exported (UTC)**: `{stamp}`",
        f"- **Mode**: `{'REVIEW EXPORT (Includes Unapproved Drafts — DO NOT SEND)' if include_unapproved else 'APPROVED SUBMISSION EXPORT (Manual Review Complete)'}`",
        f"- **Total Drafts**: `{len(rows)}`",
        "",
    ]
    if not rows:
        md_lines.append("No matching outreach drafts available.")
    else:
        for r in rows:
            label = (
                "APPROVED"
                if r["lifecycle_status"] == "approved"
                else f"UNAPPROVED ({r['lifecycle_status']}) — DO NOT SEND"
            )
            md_lines.extend(
                [
                    f"## Draft #{r['draft_id']} — {r['company_name']} ({r['channel']} / {r['draft_type']}) [{label}]",
                    f"- **Contact**: {r['contact_name'] or '(role-only)'} — {r['contact_title'] or 'Finance Head (India)'}",
                    f"- **Trigger**: {r['trigger_summary']} (`{r['event_date']}`) | Source: {r['trigger_source_url']}",
                    f"- **Fact-Check**: `{r['fact_check_status']}` | **Version**: `{r['version']}`",
                ]
            )
            if r["subject"]:
                md_lines.append(f"- **Subject**: {r['subject']}")
            md_lines.extend(["", r["body"], ""])

    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return ExportResult(
        csv_path=csv_path,
        markdown_path=md_path,
        row_count=len(rows),
        include_unapproved=include_unapproved,
    )


def _format_evidence_refs(snapshot_json: str | None) -> str:
    if not snapshot_json:
        return ""
    try:
        data = json.loads(snapshot_json)
        if isinstance(data, dict):
            ids = ",".join(str(x) for x in data.get("evidence_ids", []))
            url = str(data.get("trigger_source_url") or "")
            return f"{ids} | {url}".strip(" |")
    except json.JSONDecodeError:
        pass
    return ""
