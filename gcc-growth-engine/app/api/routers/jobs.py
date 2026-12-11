"""Background jobs and durable run history endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.dependencies import get_db_path, get_job_manager
from app.services.dashboard_service import get_run_detail, list_runs
from app.services.job_manager import JobManager

router = APIRouter(tags=["jobs-and-runs"])


@router.get("/jobs")
def get_jobs(
    limit: int = Query(default=20, ge=1, le=100),
    job_manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    return {"items": [j.to_dict() for j in job_manager.list_jobs(limit=limit)]}


@router.get("/jobs/{job_id}")
def get_job(
    job_id: str,
    job_manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    job = job_manager.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return job.to_dict()


@router.post("/jobs/{job_id}/cancel")
def cancel_job(
    job_id: str,
    job_manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    job = job_manager.request_cancel(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return job.to_dict()


@router.get("/runs")
def get_runs(
    page: int = Query(default=1, ge=1, le=1000),
    page_size: int = Query(default=25, ge=1, le=100),
    db_path: Path = Depends(get_db_path),
) -> dict[str, Any]:
    return list_runs(db_path, page=page, page_size=page_size)


@router.get("/runs/{run_id}")
def get_run(run_id: int, db_path: Path = Depends(get_db_path)) -> dict[str, Any]:
    run = get_run_detail(db_path, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    return run
