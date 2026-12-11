"""CLI entry point for Phase 2 Claude-powered GCC discovery."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.services.discovery import DiscoveryRunSummary, run_discovery


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for python -m app.discover."""
    parser = argparse.ArgumentParser(
        prog="python -m app.discover",
        description="Discover recent Indian GCC announcements using Claude + web search.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show configuration, date window, and generated queries without calling Claude.",
    )
    parser.add_argument(
        "--window-days",
        type=int,
        default=None,
        help="Inclusive lookback window in days (overrides WINDOW_DAYS).",
    )
    parser.add_argument(
        "--max-candidates",
        type=int,
        default=None,
        help="Maximum accepted candidates for this run (overrides MAX_CANDIDATES).",
    )
    parser.add_argument(
        "--max-web-searches",
        type=int,
        default=None,
        help="Maximum web searches allowed for this run (overrides MAX_WEB_SEARCHES).",
    )
    parser.add_argument(
        "--max-output-tokens",
        type=int,
        default=None,
        help="Maximum output tokens per request (overrides MAX_OUTPUT_TOKENS).",
    )
    parser.add_argument(
        "--cities",
        type=str,
        default=None,
        help="Comma-separated target cities (overrides TARGET_CITIES).",
    )
    return parser


def format_summary(summary: DiscoveryRunSummary) -> str:
    """Format a dry-run or live discovery summary cleanly for terminal output."""
    lines: list[str] = []
    win = summary.query_plan.date_window
    cfg = summary.run_config

    lines.append(f"[OK] Mode: {'DRY-RUN' if summary.status == 'dry_run' else 'LIVE DISCOVERY'}")
    lines.append(
        f"[OK] Date window (inclusive): {win.start_date.isoformat()} to {win.end_date.isoformat()} "
        f"({win.window_days} days)"
    )
    lines.append(
        f"[OK] Limits: max_candidates={cfg.max_candidates}, "
        f"max_web_searches={cfg.max_web_searches}, "
        f"max_api_requests={cfg.max_api_requests}, "
        f"max_output_tokens={cfg.max_output_tokens}"
    )
    lines.append(f"[OK] Target cities: {', '.join(summary.query_plan.target_cities)}")
    lines.append(f"[OK] Generated {len(summary.query_plan.queries)} search queries:")
    for idx, q in enumerate(summary.query_plan.queries, start=1):
        lines.append(f"  {idx}. [{q.signal_category}] {q.query}")

    if summary.status == "dry_run":
        lines.append("[OK] Dry-run complete. No API calls or database writes were made.")
        return "\n".join(lines)

    c = summary.counts
    u = summary.usage
    lines.append("")
    lines.append(f"Run ID: {summary.run_id} | Status: {summary.status} | Elapsed: {summary.elapsed_seconds}s")
    lines.append(
        f"Counts: discovered={c.discovered}, accepted_pending={c.accepted_pending}, "
        f"duplicate={c.duplicate}, invalid={c.invalid}, failed={c.failed}"
    )
    lines.append(
        f"Usage: input_tokens={u.input_tokens}, output_tokens={u.output_tokens}, "
        f"cache_create={u.cache_creation_input_tokens}, cache_read={u.cache_read_input_tokens}, "
        f"web_searches={u.web_search_requests}, api_requests={u.api_requests}, retries={u.retries}"
    )
    if summary.raw_archive_dir is not None:
        lines.append(f"Raw archive: {summary.raw_archive_dir}")
    if summary.error_message:
        lines.append(f"Error: {summary.error_message}")

    lines.append("")
    lines.append("Verification status: PENDING (Next stage: Phase 3 independent verification)")
    first_five = summary.accepted_candidates[:5]
    if first_five:
        lines.append(f"First {len(first_five)} accepted candidates (PENDING VERIFICATION):")
        for idx, item in enumerate(first_five, start=1):
            ev_date = item["event_date"] or "null"
            flags = f" flags={','.join(item['review_flags'])}" if item["review_flags"] else ""
            lines.append(
                f"  {idx}. {item['company']} ({item['domain']}) | {item['india_city']} | "
                f"event_date={ev_date} | PENDING{flags}\n"
                f"     {item['what_happened']}\n"
                f"     Source: {item['source_url']}"
            )
    else:
        lines.append("No accepted candidates in this run.")

    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, *, settings: Settings | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level)

    try:
        summary = run_discovery(
            active_settings,
            window_days=args.window_days,
            max_candidates=args.max_candidates,
            max_web_searches=args.max_web_searches,
            max_output_tokens=args.max_output_tokens,
            cities=args.cities,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print(format_summary(summary))
    return 0 if summary.status in {"dry_run", "completed", "partial"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
