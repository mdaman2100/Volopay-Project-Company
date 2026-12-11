"""CLI entry point for Phase 4 finance contact discovery and verification."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.services.contact_discovery import ContactDiscoverySummary, run_contact_discovery


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for python -m app.people."""
    parser = argparse.ArgumentParser(
        prog="python -m app.people",
        description="Discover and independently verify finance decision-makers for verified GCCs.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List eligible verified companies without API calls, URL fetches, or DB changes.",
    )
    parser.add_argument("--run-id", type=int, default=None, help="Filter by discovery run ID.")
    parser.add_argument("--company-id", type=int, default=None, help="Process a single company ID.")
    parser.add_argument("--limit", type=int, default=None, help="Maximum companies to process.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Refresh contacts even if recent contact evidence already exists.",
    )
    return parser


def format_people_summary(summary: ContactDiscoverySummary) -> str:
    """Format contact discovery output cleanly."""
    c = summary.counts
    u = summary.usage
    lines: list[str] = [
        f"[OK] Mode: {'DRY-RUN' if summary.status == 'dry_run' else 'FINANCE CONTACT DISCOVERY'}",
        f"[OK] Status: {summary.status} | Elapsed: {summary.elapsed_seconds}s",
        (
            f"Counts: eligible={c.eligible_companies}, processed={c.processed_companies}, "
            f"reused={c.reused_recent}, high={c.high}, medium={c.medium}, "
            f"low={c.low}, not_found={c.not_found}, rejected={c.rejected_candidates}, "
            f"failed={c.failed_companies}"
        ),
        (
            f"Usage: input_tokens={u.input_tokens}, output_tokens={u.output_tokens}, "
            f"web_searches={u.web_search_requests}, api_requests={u.api_requests}, retries={u.retries}"
        ),
    ]
    if summary.error_message:
        lines.append(f"Error: {summary.error_message}")
    if not summary.outcomes:
        lines.append("No eligible verified companies found.")
        return "\n".join(lines)

    for item in summary.outcomes[:25]:
        person = item.full_name or "(not_found)"
        lines.append(
            f"  - Company #{item.company_id} {item.company_name} ({item.company_domain}) | "
            f"{person} — {item.title} | conf={item.confidence} | review={item.review_status} | "
            f"source={item.source_url or 'none'}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, *, settings: Settings | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level)

    try:
        summary = run_contact_discovery(
            active_settings,
            run_id=args.run_id,
            company_id=args.company_id,
            limit=args.limit,
            force=args.force,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print(format_people_summary(summary))
    return 0 if summary.status != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
