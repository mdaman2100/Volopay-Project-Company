"""Tests for centralized environment configuration."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import BASE_DIR, Settings, load_settings


def test_default_config_without_api_credentials(tmp_path: Path) -> None:
    settings = load_settings(env_file=tmp_path / "missing.env", environ={})
    assert settings.app_env == "development"
    assert settings.app_host == "127.0.0.1"
    assert settings.app_port == 8000
    assert settings.database_path == (BASE_DIR / "data" / "growth.db").resolve()
    assert settings.anthropic_api_key.get_secret_value() == ""
    assert settings.anthropic_model == ""
    assert settings.has_ai_credentials() is False
    assert settings.window_days == 60
    assert settings.max_companies == 15
    assert settings.max_candidates == 25
    assert settings.max_web_searches == 10
    assert settings.max_output_tokens == 4096
    assert settings.request_timeout == 20.0
    assert settings.max_retries == 2
    assert settings.log_level == "INFO"
    assert "Bengaluru" in settings.target_cities


def test_require_ai_credentials_deferred_until_invocation(tmp_path: Path) -> None:
    settings = load_settings(env_file=tmp_path / "missing.env", environ={})
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        settings.require_ai_credentials()

    key_only = Settings(anthropic_api_key="test-key-not-real", anthropic_model="")
    with pytest.raises(RuntimeError, match="ANTHROPIC_MODEL"):
        key_only.require_ai_credentials()

    configured = Settings(
        anthropic_api_key="test-key-not-real",
        anthropic_model="claude-test-model",
    )
    assert configured.has_ai_credentials() is True
    assert configured.require_ai_credentials() == ("test-key-not-real", "claude-test-model")


def test_city_aliases_normalized_and_deduplicated() -> None:
    settings = load_settings(
        environ={"TARGET_CITIES": "Bangalore, bengaluru, Gurgaon, gurugram, Pune"}
    )
    assert settings.target_cities == ["Bengaluru", "Gurugram", "Pune"]


def test_relative_and_absolute_database_path_resolution(tmp_path: Path) -> None:
    rel_settings = load_settings(environ={"DATABASE_PATH": "data/custom.db"})
    assert rel_settings.database_path == (BASE_DIR / "data" / "custom.db").resolve()

    abs_target = (tmp_path / "abs.db").resolve()
    abs_settings = load_settings(environ={"DATABASE_PATH": str(abs_target)})
    assert abs_settings.database_path == abs_target


@pytest.mark.parametrize(
    ("env_overrides",),
    [
        ({"APP_ENV": "invalid_env"},),
        ({"APP_PORT": "0"},),
        ({"APP_PORT": "65536"},),
        ({"WINDOW_DAYS": "0"},),
        ({"MAX_COMPANIES": "-1"},),
        ({"MAX_CANDIDATES": "0"},),
        ({"MAX_WEB_SEARCHES": "0"},),
        ({"MAX_OUTPUT_TOKENS": "0"},),
        ({"REQUEST_TIMEOUT": "0"},),
        ({"MAX_RETRIES": "-1"},),
        ({"LOG_LEVEL": "TRACE"},),
        ({"TARGET_CITIES": " , , "},),
        ({"DATABASE_PATH": "   "},),
        ({"RESEARCH_TIMEZONE": "Invalid/Zone"},),
    ],
)
def test_invalid_configuration_rejected(env_overrides: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        load_settings(environ=env_overrides)


def test_gemini_credentials_supported_alongside_anthropic() -> None:
    gem_only = Settings(gemini_api_key="AIza-test", gemini_model="")
    with pytest.raises(RuntimeError, match="GEMINI_MODEL"):
        gem_only.require_ai_credentials()

    gem = Settings(gemini_api_key="AIza-test", gemini_model="gemini-2.5-flash")
    assert gem.active_ai_provider() == "gemini"
    assert gem.has_ai_credentials() is True
    assert gem.require_ai_credentials() == ("AIza-test", "gemini-2.5-flash")
