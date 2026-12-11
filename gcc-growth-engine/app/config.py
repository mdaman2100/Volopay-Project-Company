"""Centralized, typed configuration for GCC Growth Engine."""

from __future__ import annotations

import os
from datetime import timedelta, timezone, tzinfo
from functools import lru_cache
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

BASE_DIR = Path(__file__).resolve().parent.parent

_TZ_FALLBACKS: dict[str, tzinfo] = {
    "Asia/Kolkata": timezone(timedelta(hours=5, minutes=30), name="IST"),
    "Asia/Calcutta": timezone(timedelta(hours=5, minutes=30), name="IST"),
    "UTC": timezone.utc,
}


def resolve_timezone(tz_name: str) -> tzinfo:
    """Resolve an IANA timezone name, falling back cleanly for built-in zones on Windows."""
    cleaned = tz_name.strip()
    try:
        return ZoneInfo(cleaned)
    except ZoneInfoNotFoundError:
        if cleaned in _TZ_FALLBACKS:
            return _TZ_FALLBACKS[cleaned]
        raise

SUPPORTED_ENVS = frozenset({"development", "test", "staging", "production"})
SUPPORTED_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
SUPPORTED_WEB_SEARCH_TOOLS = frozenset(
    {"web_search_20250305", "web_search_20260209", "web_search_20260318"}
)

DEFAULT_TARGET_CITIES = (
    "Bengaluru",
    "Hyderabad",
    "Pune",
    "Chennai",
    "Delhi NCR",
    "Ahmedabad",
    "Kochi",
    "Mumbai",
)

CITY_ALIASES: dict[str, str] = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "gurgaon": "Gurugram",
    "gurugram": "Gurugram",
    "bombay": "Mumbai",
    "mumbai": "Mumbai",
    "madras": "Chennai",
    "chennai": "Chennai",
    "hyderabad": "Hyderabad",
    "pune": "Pune",
    "delhi ncr": "Delhi NCR",
    "delhi-ncr": "Delhi NCR",
    "ncr": "Delhi NCR",
    "new delhi": "Delhi NCR",
    "noida": "Delhi NCR",
    "ahmedabad": "Ahmedabad",
    "kochi": "Kochi",
    "cochin": "Kochi",
    "calcutta": "Kolkata",
    "kolkata": "Kolkata",
}


def normalize_city(city: str) -> str:
    """Normalize an Indian city name using known aliases while preserving clean casing."""
    cleaned = " ".join(city.strip().split())
    if not cleaned:
        return ""
    return CITY_ALIASES.get(cleaned.lower(), cleaned)


def parse_target_cities(raw_cities: str | list[str] | tuple[str, ...]) -> list[str]:
    """Parse, normalize, and deduplicate target cities while preserving order."""
    if isinstance(raw_cities, str):
        items = [part.strip() for part in raw_cities.split(",")]
    else:
        items = [str(part).strip() for part in raw_cities]

    normalized: list[str] = []
    seen: set[str] = set()
    for item in items:
        city = normalize_city(item)
        if not city:
            continue
        key = city.lower()
        if key not in seen:
            seen.add(key)
            normalized.append(city)

    if not normalized:
        raise ValueError("TARGET_CITIES must contain at least one non-empty city")
    return normalized


class Settings(BaseModel):
    """Validated runtime settings loaded from environment variables and .env."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8000, ge=1, le=65535)
    database_path: Path = Field(default_factory=lambda: BASE_DIR / "data" / "growth.db")
    anthropic_api_key: SecretStr = Field(default=SecretStr(""))
    anthropic_model: str = ""
    gemini_api_key: SecretStr = Field(default=SecretStr(""))
    gemini_model: str = ""
    window_days: int = Field(default=60, gt=0)
    max_companies: int = Field(default=15, gt=0)
    max_candidates: int = Field(default=25, gt=0)
    max_web_searches: int = Field(default=10, gt=0)
    max_api_requests: int = Field(default=4, gt=0)
    max_output_tokens: int = Field(default=4096, gt=0)
    request_timeout: float = Field(default=20.0, gt=0.0)
    max_retries: int = Field(default=2, ge=0)
    web_search_tool_type: str = "web_search_20250305"
    research_timezone: str = "Asia/Kolkata"
    fetch_max_bytes: int = Field(default=2_097_152, gt=0)
    fetch_max_redirects: int = Field(default=5, ge=0, le=10)
    fetch_concurrency: int = Field(default=4, ge=1, le=16)
    contact_max_searches_per_company: int = Field(default=3, gt=0, le=10)
    contact_recency_days: int = Field(default=30, gt=0)
    log_level: str = "INFO"
    target_cities: list[str] = Field(default_factory=lambda: list(DEFAULT_TARGET_CITIES))

    @field_validator("app_env")
    @classmethod
    def validate_app_env(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in SUPPORTED_ENVS:
            allowed = ", ".join(sorted(SUPPORTED_ENVS))
            raise ValueError(f"APP_ENV must be one of: {allowed}")
        return normalized

    @field_validator("app_host")
    @classmethod
    def validate_app_host(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("APP_HOST must not be empty")
        return cleaned

    @field_validator("database_path", mode="before")
    @classmethod
    def resolve_database_path(cls, value: str | Path) -> Path:
        raw = str(value).strip() if not isinstance(value, Path) else str(value)
        if not raw:
            raise ValueError("DATABASE_PATH must not be empty")
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = BASE_DIR / path
        return path.resolve()

    @field_validator("anthropic_model", "gemini_model")
    @classmethod
    def normalize_model(cls, value: str) -> str:
        return value.strip()

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in SUPPORTED_LOG_LEVELS:
            allowed = ", ".join(sorted(SUPPORTED_LOG_LEVELS))
            raise ValueError(f"LOG_LEVEL must be one of: {allowed}")
        return normalized

    @field_validator("target_cities", mode="before")
    @classmethod
    def validate_target_cities(cls, value: str | list[str] | tuple[str, ...]) -> list[str]:
        return parse_target_cities(value)

    @field_validator("web_search_tool_type")
    @classmethod
    def validate_web_search_tool_type(cls, value: str) -> str:
        normalized = value.strip()
        if normalized not in SUPPORTED_WEB_SEARCH_TOOLS:
            allowed = ", ".join(sorted(SUPPORTED_WEB_SEARCH_TOOLS))
            raise ValueError(f"WEB_SEARCH_TOOL_TYPE must be one of: {allowed}")
        return normalized

    @field_validator("research_timezone")
    @classmethod
    def validate_research_timezone(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("RESEARCH_TIMEZONE must not be empty")
        try:
            resolve_timezone(cleaned)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Invalid RESEARCH_TIMEZONE: {cleaned}") from exc
        return cleaned

    def active_ai_provider(self) -> str | None:
        """Return 'anthropic' or 'gemini' when both key and model are configured."""
        if self.anthropic_api_key.get_secret_value().strip() and self.anthropic_model:
            return "anthropic"
        if self.gemini_api_key.get_secret_value().strip() and self.gemini_model:
            return "gemini"
        return None

    def active_model_name(self) -> str:
        """Return the model ID for the active AI provider, or empty string if unconfigured."""
        provider = self.active_ai_provider()
        if provider == "anthropic":
            return self.anthropic_model
        if provider == "gemini":
            return self.gemini_model
        return ""

    def has_ai_credentials(self) -> bool:
        """Return True when either Anthropic or Gemini credentials (key + model) are configured."""
        return self.active_ai_provider() is not None

    def require_ai_credentials(self) -> tuple[str, str]:
        """Return (api_key, model) or raise RuntimeError when live AI credentials are missing."""
        provider = self.active_ai_provider()
        if provider == "anthropic":
            return self.anthropic_api_key.get_secret_value().strip(), self.anthropic_model
        if provider == "gemini":
            return self.gemini_api_key.get_secret_value().strip(), self.gemini_model

        if self.anthropic_api_key.get_secret_value().strip() and not self.anthropic_model:
            raise RuntimeError("ANTHROPIC_MODEL must be explicitly configured for live AI operations")
        if self.gemini_api_key.get_secret_value().strip() and not self.gemini_model:
            raise RuntimeError("GEMINI_MODEL must be explicitly configured when using GEMINI_API_KEY")
        raise RuntimeError("ANTHROPIC_API_KEY (or GEMINI_API_KEY) is required for live AI operations")


_ENV_KEY_MAP: dict[str, str] = {
    "APP_ENV": "app_env",
    "APP_HOST": "app_host",
    "APP_PORT": "app_port",
    "DATABASE_PATH": "database_path",
    "ANTHROPIC_API_KEY": "anthropic_api_key",
    "ANTHROPIC_MODEL": "anthropic_model",
    "GEMINI_API_KEY": "gemini_api_key",
    "GEMINI_MODEL": "gemini_model",
    "WINDOW_DAYS": "window_days",
    "MAX_COMPANIES": "max_companies",
    "MAX_CANDIDATES": "max_candidates",
    "MAX_WEB_SEARCHES": "max_web_searches",
    "MAX_API_REQUESTS": "max_api_requests",
    "MAX_OUTPUT_TOKENS": "max_output_tokens",
    "REQUEST_TIMEOUT": "request_timeout",
    "MAX_RETRIES": "max_retries",
    "WEB_SEARCH_TOOL_TYPE": "web_search_tool_type",
    "RESEARCH_TIMEZONE": "research_timezone",
    "FETCH_MAX_BYTES": "fetch_max_bytes",
    "FETCH_MAX_REDIRECTS": "fetch_max_redirects",
    "FETCH_CONCURRENCY": "fetch_concurrency",
    "CONTACT_MAX_SEARCHES_PER_COMPANY": "contact_max_searches_per_company",
    "CONTACT_RECENCY_DAYS": "contact_recency_days",
    "LOG_LEVEL": "log_level",
    "TARGET_CITIES": "target_cities",
}


def load_settings(
    env_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Load and validate Settings from an optional .env file and environment mapping."""
    merged: dict[str, str] = {}

    if env_file is None:
        default_env = BASE_DIR / ".env"
        if default_env.is_file():
            env_file = default_env

    if env_file is not None and env_file.is_file():
        for key, val in dotenv_values(env_file).items():
            if val is not None:
                merged[key] = val

    source_env = os.environ if environ is None else environ
    for key in _ENV_KEY_MAP:
        if key in source_env:
            merged[key] = source_env[key]

    kwargs: dict[str, object] = {}
    for env_key, field_name in _ENV_KEY_MAP.items():
        if env_key in merged:
            kwargs[field_name] = merged[env_key]

    return Settings(**kwargs)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return load_settings()


def clear_settings_cache() -> None:
    """Clear the cached Settings instance (useful in tests)."""
    get_settings.cache_clear()
