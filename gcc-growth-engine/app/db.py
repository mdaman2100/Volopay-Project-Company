"""SQLite database connection, initialization, and transaction management."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.config import BASE_DIR

SCHEMA_VERSION = 1
DEFAULT_SCHEMA_PATH = BASE_DIR / "schema.sql"
REQUIRED_TABLES = frozenset(
    {"schema_migrations", "companies", "runs", "triggers", "contacts", "drafts", "audit_logs"}
)


def utc_now_iso() -> str:
    """Return the current UTC timestamp as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _configure_connection(conn: sqlite3.Connection, *, read_only: bool = False) -> None:
    """Apply required SQLite pragmas per connection."""
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    if not read_only:
        conn.execute("PRAGMA journal_mode = WAL;")


def get_connection(db_path: Path) -> sqlite3.Connection:
    """Open a configured SQLite connection to db_path."""
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    _configure_connection(conn, read_only=False)
    return conn


@contextmanager
def connection_context(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Context manager that opens and safely closes a SQLite connection."""
    conn = get_connection(db_path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit transaction context manager with automatic commit/rollback."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN;")
    try:
        yield conn
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    else:
        if conn.in_transaction:
            conn.commit()


def get_schema_version(conn: sqlite3.Connection) -> int:
    """Return the latest applied schema version, or 0 if uninitialized."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations';"
    ).fetchone()
    if row is None:
        return 0
    version_row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations;").fetchone()
    return int(version_row["v"]) if version_row else 0


def init_db(db_path: Path, schema_path: Path | None = None) -> int:
    """Idempotently initialize the SQLite database without deleting existing data."""
    resolved_schema = schema_path or DEFAULT_SCHEMA_PATH
    if not resolved_schema.is_file():
        raise FileNotFoundError(f"Schema file not found: {resolved_schema}")

    db_path.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = resolved_schema.read_text(encoding="utf-8")

    with connection_context(db_path) as conn:
        # executescript issues an implicit COMMIT before running DDL statements.
        conn.executescript(schema_sql)
        with transaction(conn):
            conn.execute(
                """
                INSERT OR IGNORE INTO schema_migrations (version, description, applied_at)
                VALUES (?, ?, ?);
                """,
                (SCHEMA_VERSION, "Initial Phase 1 schema", utc_now_iso()),
            )
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
        return get_schema_version(conn)


def check_db_health(db_path: Path) -> tuple[bool, int | None, str | None]:
    """Check database readability and required schema presence without creating a file."""
    if not db_path.is_file():
        return False, None, "Database file does not exist"

    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0, isolation_level=None)
        _configure_connection(conn, read_only=True)
        conn.execute("SELECT 1;").fetchone()
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table';"
        ).fetchall()
        existing_tables = {row["name"] for row in rows}
        missing = REQUIRED_TABLES - existing_tables
        if missing:
            return False, None, "Database schema is incomplete"
        version = get_schema_version(conn)
        if version < SCHEMA_VERSION:
            return False, version, "Database schema version mismatch"
        return True, version, None
    except sqlite3.Error:
        return False, None, "Database connection failed"
    finally:
        if conn is not None:
            conn.close()
