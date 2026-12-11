"""Bounded in-process background job manager with SQLite durability."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db import connection_context, init_db, transaction, utc_now_iso
from app.logging_config import get_logger

logger = get_logger(__name__)

ACTIVE_JOB_STATUSES = ("queued", "running")


class DuplicateJobError(RuntimeError):
    """Raised when a research job is already queued or running."""


@dataclass
class JobRecord:
    """Snapshot of a background job."""

    id: str
    job_type: str
    status: str
    current_stage: str
    progress_message: str
    params: dict[str, Any]
    result: dict[str, Any]
    usage: dict[str, Any]
    run_id: int | None
    cancel_requested: bool
    error_message: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "job_type": self.job_type,
            "status": self.status,
            "current_stage": self.current_stage,
            "progress_message": self.progress_message,
            "params": self.params,
            "result": self.result,
            "usage": self.usage,
            "run_id": self.run_id,
            "cancel_requested": self.cancel_requested,
            "error_message": self.error_message,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class JobManager:
    """Single-worker local background job runner with durable SQLite state."""

    def __init__(self, db_path: Path, settings: Settings) -> None:
        self._db_path = db_path
        self._settings = settings
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gcc-job")

    def mark_interrupted_on_startup(self) -> None:
        """Mark any leftover queued/running jobs from prior process crashes as failed."""
        if not self._db_path.is_file():
            return
        init_db(self._db_path)
        now = utc_now_iso()
        with connection_context(self._db_path) as conn:
            with transaction(conn):
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'failed',
                        error_message = 'Interrupted by application restart',
                        finished_at = ?
                    WHERE status IN ('queued', 'running');
                    """,
                    (now,),
                )
                conn.execute(
                    """
                    UPDATE runs
                    SET status = 'failed',
                        error_message = COALESCE(error_message, 'Interrupted by application restart'),
                        finished_at = ?
                    WHERE status = 'running' AND finished_at IS NULL;
                    """,
                    (now,),
                )

    def submit(
        self,
        *,
        job_type: str,
        params: dict[str, Any],
        runner: Callable[[JobContext], dict[str, Any]],
    ) -> JobRecord:
        """Enqueue a background job unless another research job is active."""
        init_db(self._db_path)
        with self._lock:
            with connection_context(self._db_path) as conn:
                active = conn.execute(
                    "SELECT id, job_type, status FROM jobs WHERE status IN ('queued', 'running') LIMIT 1;"
                ).fetchone()
                if active is not None:
                    raise DuplicateJobError(
                        f"Job {active['id']} ({active['job_type']}) is already {active['status']}"
                    )

                job_id = uuid.uuid4().hex[:16]
                now = utc_now_iso()
                with transaction(conn):
                    conn.execute(
                        """
                        INSERT INTO jobs (
                            id, job_type, status, current_stage, progress_message,
                            params_json, created_at
                        ) VALUES (?, ?, 'queued', 'queued', 'Job queued', ?, ?);
                        """,
                        (job_id, job_type, json.dumps(params), now),
                    )
                record = self.get_job(job_id)
                assert record is not None

            self._executor.submit(self._execute_job, job_id, runner)
            return record

    def _execute_job(
        self,
        job_id: str,
        runner: Callable[[JobContext], dict[str, Any]],
    ) -> None:
        ctx = JobContext(manager=self, job_id=job_id)
        try:
            # Check if cancelled while queued
            if ctx.is_cancel_requested():
                self._finish_job(
                    job_id,
                    status="cancelled",
                    stage="cancelled",
                    message="Cancelled before execution started",
                    result={},
                    usage={},
                )
                return

            self._update_job(
                job_id,
                status="running",
                started_at=utc_now_iso(),
                current_stage="starting",
                progress_message="Starting job execution",
            )
            outcome = runner(ctx)
            final_status = str(outcome.get("final_status") or "completed")
            if ctx.is_cancel_requested() and final_status not in {
                "cancelled",
                "partially_completed",
            }:
                final_status = "cancelled"
            self._finish_job(
                job_id,
                status=final_status,
                stage=str(outcome.get("stage") or final_status),
                message=str(outcome.get("message") or f"Job {final_status}"),
                result=outcome.get("result") or {},
                usage=outcome.get("usage") or {},
                run_id=outcome.get("run_id"),
                error_message=outcome.get("error_message"),
            )
        except Exception as exc:
            logger.error(
                "Background job %s failed: %s",
                job_id,
                type(exc).__name__,
                extra={"stage": "jobs"},
            )
            self._finish_job(
                job_id,
                status="failed",
                stage="failed",
                message="Job failed",
                result={},
                usage={},
                error_message=f"{type(exc).__name__}: {exc}"[:500],
            )

    def get_job(self, job_id: str) -> JobRecord | None:
        if not self._db_path.is_file():
            return None
        with connection_context(self._db_path) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'jobs';"
            ).fetchone()
            if has_table is None:
                return None
            row = conn.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone()
            if row is None:
                return None
            return _row_to_job(row)

    def list_jobs(self, limit: int = 20) -> list[JobRecord]:
        if not self._db_path.is_file():
            return []
        with connection_context(self._db_path) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'jobs';"
            ).fetchone()
            if has_table is None:
                return []
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?;",
                (limit,),
            ).fetchall()
            return [_row_to_job(r) for r in rows]

    def request_cancel(self, job_id: str) -> JobRecord | None:
        """Request cooperative cancellation between processing steps."""
        with self._lock:
            job = self.get_job(job_id)
            if job is None:
                return None
            if job.status in {"completed", "partially_completed", "failed", "cancelled"}:
                return job
            with connection_context(self._db_path) as conn:
                with transaction(conn):
                    if job.status == "queued":
                        conn.execute(
                            """
                            UPDATE jobs
                            SET cancel_requested = 1,
                                status = 'cancelled',
                                current_stage = 'cancelled',
                                progress_message = 'Cancelled while queued',
                                finished_at = ?
                            WHERE id = ?;
                            """,
                            (utc_now_iso(), job_id),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE jobs
                            SET cancel_requested = 1,
                                progress_message = 'Cancellation requested (waiting for current step)'
                            WHERE id = ?;
                            """,
                            (job_id,),
                        )
            return self.get_job(job_id)

    def _update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        current_stage: str | None = None,
        progress_message: str | None = None,
        run_id: int | None = None,
        usage: dict[str, Any] | None = None,
        started_at: str | None = None,
    ) -> None:
        sets: list[str] = []
        vals: list[Any] = []
        if status is not None:
            sets.append("status = ?")
            vals.append(status)
        if current_stage is not None:
            sets.append("current_stage = ?")
            vals.append(current_stage)
        if progress_message is not None:
            sets.append("progress_message = ?")
            vals.append(progress_message)
        if run_id is not None:
            sets.append("run_id = ?")
            vals.append(run_id)
        if usage is not None:
            sets.append("usage_json = ?")
            vals.append(json.dumps(usage))
        if started_at is not None:
            sets.append("started_at = ?")
            vals.append(started_at)
        if not sets:
            return
        vals.append(job_id)
        with connection_context(self._db_path) as conn:
            with transaction(conn):
                conn.execute(
                    f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?;",
                    tuple(vals),
                )

    def _finish_job(
        self,
        job_id: str,
        *,
        status: str,
        stage: str,
        message: str,
        result: dict[str, Any],
        usage: dict[str, Any],
        run_id: int | None = None,
        error_message: str | None = None,
    ) -> None:
        with connection_context(self._db_path) as conn:
            with transaction(conn):
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?,
                        current_stage = ?,
                        progress_message = ?,
                        result_json = ?,
                        usage_json = ?,
                        run_id = COALESCE(?, run_id),
                        error_message = ?,
                        finished_at = ?
                    WHERE id = ?;
                    """,
                    (
                        status,
                        stage,
                        message,
                        json.dumps(result),
                        json.dumps(usage),
                        run_id,
                        error_message,
                        utc_now_iso(),
                        job_id,
                    ),
                )

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


class JobContext:
    """Context passed to running background jobs for progress & cancellation checks."""

    def __init__(self, *, manager: JobManager, job_id: str) -> None:
        self._manager = manager
        self.job_id = job_id

    def update(
        self,
        *,
        stage: str,
        message: str,
        run_id: int | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None:
        self._manager._update_job(
            self.job_id,
            current_stage=stage,
            progress_message=message,
            run_id=run_id,
            usage=usage,
        )

    def is_cancel_requested(self) -> bool:
        job = self._manager.get_job(self.job_id)
        return bool(job and job.cancel_requested)


def _row_to_job(row: Any) -> JobRecord:
    return JobRecord(
        id=str(row["id"]),
        job_type=str(row["job_type"]),
        status=str(row["status"]),
        current_stage=str(row["current_stage"]),
        progress_message=str(row["progress_message"]),
        params=json.loads(row["params_json"] or "{}"),
        result=json.loads(row["result_json"] or "{}"),
        usage=json.loads(row["usage_json"] or "{}"),
        run_id=row["run_id"],
        cancel_requested=bool(row["cancel_requested"]),
        error_message=row["error_message"],
        created_at=str(row["created_at"]),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
    )
