"""Shared pytest fixtures for offline Phase 1 tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings, clear_settings_cache
from app.db import init_db


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> None:
    clear_settings_cache()


@pytest.fixture()
def temp_db_path(tmp_path: Path) -> Path:
    """Return an isolated temporary SQLite database path."""
    return tmp_path / "test_growth.db"


@pytest.fixture()
def initialized_db(temp_db_path: Path) -> Path:
    """Initialize and return a temporary SQLite database."""
    init_db(temp_db_path)
    return temp_db_path


@pytest.fixture()
def test_settings(temp_db_path: Path) -> Settings:
    """Return isolated offline test settings without API credentials."""
    return Settings(
        app_env="test",
        app_host="127.0.0.1",
        app_port=8000,
        database_path=temp_db_path,
        anthropic_api_key="",
        anthropic_model="",
        log_level="WARNING",
    )
