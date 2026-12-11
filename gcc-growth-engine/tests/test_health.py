"""Tests for FastAPI startup, status, and /health endpoint."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_startup_and_health_without_api_credentials(test_settings: Settings) -> None:
    app = create_app(test_settings)
    with TestClient(app) as client:
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        root_body = root_resp.json()
        assert root_body["service"] == "GCC Growth Engine"
        assert root_body["status"] == "ok"

        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        health_body = health_resp.json()
        assert health_body == {
            "status": "ok",
            "app_env": "test",
            "database": "ok",
            "schema_version": 1,
        }


def test_health_reports_database_failure_when_missing_or_corrupt(
    test_settings: Settings, tmp_path: Path
) -> None:
    app = create_app(test_settings)
    with TestClient(app) as client:
        # Simulate missing database file after startup
        missing_db = tmp_path / "does_not_exist.db"
        app.state.db_path = missing_db
        resp_missing = client.get("/health")
        assert resp_missing.status_code == 503
        body_missing = resp_missing.json()
        assert body_missing["status"] == "error"
        assert body_missing["database"] == "error"
        assert "does_not_exist" not in str(body_missing)

        # Simulate corrupted database file
        corrupt_db = tmp_path / "corrupt.db"
        corrupt_db.write_bytes(b"not a valid sqlite file")
        app.state.db_path = corrupt_db
        resp_corrupt = client.get("/health")
        assert resp_corrupt.status_code == 503
        assert resp_corrupt.json()["database"] == "error"
