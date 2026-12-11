"""Tests for SQLite schema, constraints, idempotency, and transactions."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db import (
    SCHEMA_VERSION,
    connection_context,
    get_schema_version,
    init_db,
    transaction,
    utc_now_iso,
)


def _insert_run(conn: sqlite3.Connection) -> int:
    cur = conn.execute(
        """
        INSERT INTO runs (started_at, status, params_json)
        VALUES (?, 'running', '{}');
        """,
        (utc_now_iso(),),
    )
    return int(cur.lastrowid)


def _insert_company(conn: sqlite3.Connection, domain: str = "acme.example") -> int:
    now = utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO companies (name, domain, india_city, created_at, updated_at)
        VALUES (?, ?, 'Bengaluru', ?, ?);
        """,
        ("Acme Corp", domain, now, now),
    )
    return int(cur.lastrowid)


def test_db_creation_and_idempotent_reinit_preserves_data(temp_db_path: Path) -> None:
    version1 = init_db(temp_db_path)
    assert version1 == SCHEMA_VERSION

    with connection_context(temp_db_path) as conn:
        with transaction(conn):
            _insert_company(conn, "keepme.example")

    version2 = init_db(temp_db_path)
    assert version2 == SCHEMA_VERSION

    with connection_context(temp_db_path) as conn:
        assert get_schema_version(conn) == SCHEMA_VERSION
        count = conn.execute("SELECT COUNT(*) AS c FROM companies;").fetchone()["c"]
        assert count == 1


def test_duplicate_company_domain_rejected(initialized_db: Path) -> None:
    with connection_context(initialized_db) as conn:
        with transaction(conn):
            _insert_company(conn, "dup.example")
        with pytest.raises(sqlite3.IntegrityError):
            with transaction(conn):
                _insert_company(conn, "dup.example")


def test_duplicate_trigger_rejected_but_multiple_urls_allowed(initialized_db: Path) -> None:
    with connection_context(initialized_db) as conn:
        with transaction(conn):
            company_id = _insert_company(conn, "multi.example")
            run_id = _insert_run(conn)
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO triggers (
                    company_id, run_id, trigger_type, summary, source_url, evidence_quote, created_at
                ) VALUES (?, ?, 'new_gcc', 'Opened Bengaluru hub', 'https://example.com/news-1', 'opened hub in Bengaluru', ?);
                """,
                (company_id, run_id, now),
            )
            conn.execute(
                """
                INSERT INTO triggers (
                    company_id, run_id, trigger_type, summary, source_url, evidence_quote, created_at
                ) VALUES (?, ?, 'expansion', 'Expanded Pune team', 'https://example.com/news-2', 'expanded team in Pune', ?);
                """,
                (company_id, run_id, now),
            )

        with pytest.raises(sqlite3.IntegrityError):
            with transaction(conn):
                conn.execute(
                    """
                    INSERT INTO triggers (
                        company_id, run_id, trigger_type, summary, source_url, evidence_quote, created_at
                    ) VALUES (?, ?, 'new_gcc', 'Duplicate URL', 'https://example.com/news-1', 'duplicate quote', ?);
                    """,
                    (company_id, run_id, utc_now_iso()),
                )


def test_foreign_key_enforcement(initialized_db: Path) -> None:
    with connection_context(initialized_db) as conn:
        with transaction(conn):
            run_id = _insert_run(conn)
        with pytest.raises(sqlite3.IntegrityError):
            with transaction(conn):
                conn.execute(
                    """
                    INSERT INTO triggers (
                        company_id, run_id, trigger_type, summary, source_url, evidence_quote, created_at
                    ) VALUES (9999, ?, 'new_gcc', 'Missing company', 'https://example.com/fk', 'quote', ?);
                    """,
                    (run_id, utc_now_iso()),
                )


@pytest.mark.parametrize(
    ("sql",),
    [
        (
            "INSERT INTO runs (started_at, status) VALUES ('2026-12-01T00:00:00+00:00', 'bogus');",
        ),
        (
            "INSERT INTO runs (started_at, status, found) VALUES ('2026-12-01T00:00:00+00:00', 'running', -1);",
        ),
        (
            "INSERT INTO companies (name, domain, score, created_at, updated_at) "
            "VALUES ('Bad', 'bad.example', -5, '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00');",
        ),
    ],
)
def test_invalid_enum_and_negative_counts_rejected_in_db(
    initialized_db: Path, sql: str
) -> None:
    with connection_context(initialized_db) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            with transaction(conn):
                conn.execute(sql)


def test_contact_db_constraints_enforce_evidence_and_not_found(initialized_db: Path) -> None:
    with connection_context(initialized_db) as conn:
        with transaction(conn):
            company_id = _insert_company(conn, "contacts.example")

        # Named contact without source_url must fail
        with pytest.raises(sqlite3.IntegrityError):
            with transaction(conn):
                conn.execute(
                    """
                    INSERT INTO contacts (company_id, full_name, title, confidence, created_at)
                    VALUES (?, 'Jane Doe', 'India CFO', 'high', ?);
                    """,
                    (company_id, utc_now_iso()),
                )

        # not_found contact with full_name must fail
        with pytest.raises(sqlite3.IntegrityError):
            with transaction(conn):
                conn.execute(
                    """
                    INSERT INTO contacts (company_id, full_name, title, source_url, confidence, created_at)
                    VALUES (?, 'Invented Name', 'India CFO', 'https://example.com/bio', 'not_found', ?);
                    """,
                    (company_id, utc_now_iso()),
                )


def test_transaction_rollback_on_exception(initialized_db: Path) -> None:
    with connection_context(initialized_db) as conn:
        with pytest.raises(RuntimeError, match="forced failure"):
            with transaction(conn):
                _insert_company(conn, "rollback.example")
                raise RuntimeError("forced failure")

        row = conn.execute(
            "SELECT id FROM companies WHERE domain = 'rollback.example';"
        ).fetchone()
        assert row is None
