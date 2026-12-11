"""Tests for python -m app.discover CLI dry-run and credential checks."""

from __future__ import annotations

from pathlib import Path

from app.config import Settings
from app.discover import main


def test_cli_dry_run_succeeds_without_credentials(tmp_path: Path, capsys: object) -> None:
    settings = Settings(
        app_env="test",
        database_path=tmp_path / "unused.db",
        anthropic_api_key="",
        anthropic_model="",
        log_level="WARNING",
    )
    exit_code = main(
        ["--dry-run", "--cities", "Pune,Hyderabad", "--max-candidates", "10"],
        settings=settings,
    )
    assert exit_code == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert "DRY-RUN" in captured.out
    assert "Pune, Hyderabad" in captured.out
    assert "max_candidates=10" in captured.out
    assert not (tmp_path / "unused.db").exists()


def test_cli_live_mode_fails_cleanly_without_credentials(tmp_path: Path, capsys: object) -> None:
    settings = Settings(
        app_env="test",
        database_path=tmp_path / "unused.db",
        anthropic_api_key="",
        anthropic_model="",
        log_level="WARNING",
    )
    exit_code = main(["--window-days", "60"], settings=settings)
    assert exit_code == 1
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert "ANTHROPIC_API_KEY" in captured.err
