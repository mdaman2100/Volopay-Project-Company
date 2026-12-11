"""CLI entry point for Phase 3 independent source verification."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.services.verification import VerificationRunSummary, run_verification


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for python -m app.verify."""
    parser = argparse.ArgumentParser(
        prog="python -m app.verify",
        description="Independently verify pending GCC triggers against public sources.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List eligible records without network calls or database mutations.",
    )
    parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="Verify triggers belonging to a specific discovery run ID.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of eligible triggers to process.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Explicitly re-verify already verified or rejected triggers.",
    )
    return parser


def format_verification_summary(summary: VerificationRunSummary) -> str:
    """Format verification output concisely for terminal inspection."""
    c = summary.counts
    lines: list[str] = [
        f"[OK] Mode: {'DRY-RUN' if summary.status == 'dry_run' else 'INDEPENDENT VERIFICATION'}",
        f"[OK] Status: {summary.status} | Elapsed: {summary.elapsed_seconds}s",
        (
            f"Counts: eligible={c.eligible}, processed={c.processed}, verified={c.verified}, "
            f"rejected={c.rejected}, needs_review={c.needs_review}, "
            f"duplicate={c.duplicate}, failed={c.failed}"
        ),
    ]
    if summary.error_message:
        lines.append(f"Error: {summary.error_message}")

    if not summary.outcomes:
        lines.append("No eligible triggers found.")
        return "\n".join(lines)

    for outcome in summary.outcomes[:25]:
        reasons = ", ".join(outcome.reason_codes)
        lines.append(
            f"  - Trigger #{outcome.trigger_id} (run={outcome.run_id}) | "
            f"{outcome.company_name} ({outcome.company_domain}) | "
            f"{outcome.previous_status} -> {outcome.new_status} | [{reasons}]"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, *, settings: Settings | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level)

    try:
        summary = run_verification(
            active_settings,
            run_id=args.run_id,
            limit=args.limit,
            force=args.force,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print(format_verification_summary(summary))
    return 0 if summary.status != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
