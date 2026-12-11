"""CLI entry point for Phase 5 personalized outreach generation, review, and export."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.schemas import Channel
from app.services.draft_manager import approve_draft, recheck_draft, reject_draft
from app.services.exporter import export_outreach_drafts
from app.services.outreach_generator import (
    OutreachRunSummary,
    generate_first_touch_outreach,
    generate_followup_draft,
    generate_objection_draft,
)


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for python -m app.outreach."""
    parser = argparse.ArgumentParser(
        prog="python -m app.outreach",
        description="Generate, fact-check, review, and export grounded outreach drafts (never auto-sends).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview eligible leads without API calls or DB writes.")
    parser.add_argument("--limit", type=int, default=5, help="Max distinct companies for first-touch drafts (default: 5).")
    parser.add_argument("--company-id", type=int, default=None, help="Target a single qualified company ID.")
    parser.add_argument("--channel", choices=["email", "linkedin"], default=None, help="Override channel allocation.")
    parser.add_argument("--force", action="store_true", help="Force regeneration even if unchanged draft exists.")
    parser.add_argument("--follow-up", action="store_true", help="Generate day-5 follow-up linked to --draft-id.")
    parser.add_argument("--objection", action="store_true", help="Generate Tally/bank-card objection reply linked to --draft-id.")
    parser.add_argument("--review", action="store_true", help="Review or recheck --draft-id.")
    parser.add_argument("--draft-id", type=int, default=None, help="Target draft ID for --follow-up, --objection, or --review.")
    parser.add_argument("--decision", choices=["approve", "reject", "recheck"], default="recheck", help="Explicit review action.")
    parser.add_argument("--reason", type=str, default="Human reviewed", help="Reason recorded for approval or rejection.")
    parser.add_argument("--export", action="store_true", help="Export drafts to CSV and Markdown under data/exports/.")
    parser.add_argument("--include-unapproved", action="store_true", help="Include unapproved drafts clearly labeled DO NOT SEND.")
    return parser


def format_outreach_summary(summary: OutreachRunSummary) -> str:
    """Format outreach generation summary cleanly."""
    c = summary.counts
    u = summary.usage
    lines: list[str] = [
        f"[OK] Mode: {'DRY-RUN' if summary.status == 'dry_run' else 'OUTREACH GENERATION (DRAFTS ONLY)'}",
        f"[OK] Status: {summary.status} | Elapsed: {summary.elapsed_seconds}s",
        (
            f"Counts: eligible={c.eligible_companies}, shortfall={c.shortfall}, "
            f"generated={c.generated}, reused={c.reused_existing}, passed={c.passed}, "
            f"needs_review={c.needs_review}, failed={c.failed}, regenerated={c.regenerated}, errors={c.errors}"
        ),
        f"Usage: input_tokens={u.input_tokens}, output_tokens={u.output_tokens}, api_requests={u.api_requests}, retries={u.retries}",
    ]
    if summary.error_message:
        lines.append(f"Error: {summary.error_message}")
    if not summary.drafts:
        lines.append("No eligible qualified leads found for outreach.")
        return "\n".join(lines)

    for d in summary.drafts:
        person = d.contact_name or "(role-only placeholder)"
        lines.append(
            f"  - Draft #{d.draft_id or 'preview'} | {d.company_name} | "
            f"{d.channel}/{d.draft_type} | contact={person} ({d.contact_title}) | "
            f"fact_check={d.fact_check_status} | lifecycle={d.lifecycle_status}"
        )
        if d.subject:
            lines.append(f"    Subject: {d.subject}")
        lines.append(f"    Source: {d.trigger_source_url}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, *, settings: Settings | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level)

    try:
        if args.export:
            res = export_outreach_drafts(
                active_settings,
                include_unapproved=args.include_unapproved,
            )
            print(
                f"[OK] Exported {res.row_count} draft(s) "
                f"(include_unapproved={res.include_unapproved})\n"
                f"  CSV: {res.csv_path}\n"
                f"  Markdown: {res.markdown_path}"
            )
            return 0

        if args.review:
            if args.draft_id is None:
                raise ValueError("--review requires --draft-id")
            if args.decision == "approve":
                out = approve_draft(active_settings, draft_id=args.draft_id, reason=args.reason)
                print(f"[OK] Approved draft #{out['draft_id']} (status={out['status']})")
            elif args.decision == "reject":
                out = reject_draft(active_settings, draft_id=args.draft_id, reason=args.reason)
                print(f"[OK] Rejected draft #{out['draft_id']} (lifecycle={out['lifecycle_status']})")
            else:
                out = recheck_draft(active_settings, draft_id=args.draft_id)
                print(
                    f"[OK] Rechecked draft #{out['draft_id']} "
                    f"(fact_check={out['fact_check']['status']}, lifecycle={out['lifecycle_status']})"
                )
            return 0

        if args.follow_up:
            if args.draft_id is None:
                raise ValueError("--follow-up requires --draft-id")
            summary = generate_followup_draft(
                active_settings,
                parent_draft_id=args.draft_id,
                dry_run=args.dry_run,
                force=args.force,
            )
            print(format_outreach_summary(summary))
            return 0 if summary.status != "failed" else 1

        if args.objection:
            if args.draft_id is None:
                raise ValueError("--objection requires --draft-id")
            summary = generate_objection_draft(
                active_settings,
                parent_draft_id=args.draft_id,
                dry_run=args.dry_run,
                force=args.force,
            )
            print(format_outreach_summary(summary))
            return 0 if summary.status != "failed" else 1

        ch = Channel(args.channel) if args.channel else None
        summary = generate_first_touch_outreach(
            active_settings,
            company_id=args.company_id,
            channel=ch,
            limit=args.limit,
            dry_run=args.dry_run,
            force=args.force,
        )
        print(format_outreach_summary(summary))
        return 0 if summary.status != "failed" else 1
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
