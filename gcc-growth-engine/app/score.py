"""CLI entry point for Phase 4 deterministic lead scoring and ranking."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import date

from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.services.lead_scoring import ScoringRunSummary, run_lead_scoring


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for python -m app.score."""
    parser = argparse.ArgumentParser(
        prog="python -m app.score",
        description="Deterministically score and rank verified GCC companies without Claude.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview scores and ranking without mutating the database.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum ranked companies to display.",
    )
    parser.add_argument(
        "--as-of-date",
        type=str,
        default=None,
        help="Optional ISO date (YYYY-MM-DD) for reproducible historical scoring.",
    )
    return parser


def format_score_summary(summary: ScoringRunSummary) -> str:
    """Format ranked companies, triggers, contacts, why-now, and score breakdown."""
    lines: list[str] = [
        f"[OK] Mode: {'DRY-RUN' if summary.status == 'dry_run' else 'LEAD SCORING'}",
        (
            f"[OK] Rule: {summary.rule_version} | As-of: {summary.as_of_date} ({summary.research_timezone}) | "
            f"Elapsed: {summary.elapsed_seconds}s"
        ),
        f"Counts: eligible={summary.eligible_count}, ineligible={summary.ineligible_count}",
    ]
    if not summary.ranked_leads:
        lines.append("No eligible verified leads to rank.")
        return "\n".join(lines)

    for lead in summary.ranked_leads:
        person = lead.contact_name or "(not_found)"
        b = lead.breakdown
        lines.append(
            f"#{lead.rank} {lead.company_name} ({lead.company_domain}) | "
            f"Score: {lead.total_score}/8 ({lead.priority}) "
            f"[recency={b['recency_points']}, city={b['verified_city_points']}, "
            f"contact={b['contact_confidence_points']}, scale={b['scale_signal_points']}]\n"
            f"   Trigger ({lead.event_date}): {lead.trigger_summary}\n"
            f"   Trigger Source: {lead.trigger_source_url}\n"
            f"   Contact: {person} — {lead.contact_title} "
            f"(conf={lead.contact_confidence}, source={lead.contact_source_url or 'none'})\n"
            f"   Why now: {lead.why_now}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, *, settings: Settings | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level)

    parsed_date: date | None = None
    if args.as_of_date:
        try:
            parsed_date = date.fromisoformat(args.as_of_date)
        except ValueError:
            print("[ERROR] --as-of-date must match YYYY-MM-DD", file=sys.stderr)
            return 1

    try:
        summary = run_lead_scoring(
            active_settings,
            limit=args.limit,
            as_of_date=parsed_date,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print(format_score_summary(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
