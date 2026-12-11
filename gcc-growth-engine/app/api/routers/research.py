"""Research pipeline triggers, dry-run query config, and manual JSON import."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import Field

from app.api.dependencies import get_app_settings, get_db_path, get_job_manager
from app.config import Settings
from app.schemas import StrictBaseModel
from app.services.contact_discovery import run_contact_discovery
from app.services.discovery import build_run_config_from_settings, run_discovery
from app.services.job_manager import DuplicateJobError, JobContext, JobManager
from app.services.lead_scoring import run_lead_scoring
from app.services.query_builder import build_discovery_queries
from app.services.research_import import (
    ManualContactImportRequest,
    ManualImportRequest,
    get_import_template,
    process_manual_contact_import,
    process_manual_import,
)
from app.services.verification import run_verification

router = APIRouter(prefix="/research", tags=["research"])


class DiscoverRequest(StrictBaseModel):
    window_days: int | None = Field(default=None, ge=1, le=365)
    max_candidates: int | None = Field(default=None, ge=1, le=200)
    max_web_searches: int | None = Field(default=None, ge=1, le=100)
    cities: list[str] | str | None = None


class VerifyRequest(StrictBaseModel):
    run_id: int | None = Field(default=None, ge=1)
    limit: int | None = Field(default=25, ge=1, le=200)
    force: bool = False


class ContactsRequest(StrictBaseModel):
    run_id: int | None = Field(default=None, ge=1)
    company_id: int | None = Field(default=None, ge=1)
    limit: int | None = Field(default=15, ge=1, le=100)
    force: bool = False


class ScoreRequest(StrictBaseModel):
    limit: int | None = Field(default=25, ge=1, le=200)


class PipelineRequest(StrictBaseModel):
    window_days: int | None = Field(default=None, ge=1, le=365)
    max_candidates: int | None = Field(default=None, ge=1, le=200)
    max_web_searches: int | None = Field(default=None, ge=1, le=100)
    cities: list[str] | str | None = None
    include_contacts: bool = True


def _require_credentials_or_400(settings: Settings) -> None:
    if not settings.has_ai_credentials():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Anthropic API credentials are not configured. Use Manual JSON Import or configure .env.",
        )


def _with_db_path(settings: Settings, db_path: Path) -> Settings:
    if settings.database_path == db_path:
        return settings
    return settings.model_copy(update={"database_path": db_path})


@router.get("/config")
def research_config(
    window_days: int | None = None,
    cities: str | None = None,
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    run_cfg = build_run_config_from_settings(
        settings,
        window_days=window_days,
        cities=cities,
    )
    plan = build_discovery_queries(run_cfg, timezone_name=settings.research_timezone)
    return {
        "has_ai_credentials": settings.has_ai_credentials(),
        "research_timezone": settings.research_timezone,
        "run_config": run_cfg.model_dump(mode="json"),
        "date_window": plan.date_window.model_dump(mode="json"),
        "target_cities": plan.target_cities,
        "queries": [q.model_dump(mode="json") for q in plan.queries],
        "exclusions": plan.exclusions,
    }


@router.get("/import/template")
def research_import_template() -> dict[str, Any]:
    return get_import_template()


@router.post("/import")
def research_import(
    payload: ManualImportRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    effective = _with_db_path(settings, db_path)
    try:
        res = process_manual_import(effective, payload)
        return res.to_dict()
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/import-contacts")
def research_import_contacts(
    payload: ManualContactImportRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    effective = _with_db_path(settings, db_path)
    try:
        return process_manual_contact_import(effective, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/discover", status_code=status.HTTP_202_ACCEPTED)
def start_discover_job(
    payload: DiscoverRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
    job_manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    _require_credentials_or_400(settings)
    effective = _with_db_path(settings, db_path)

    def runner(ctx: JobContext) -> dict[str, Any]:
        ctx.update(stage="discover", message="Running Claude GCC discovery")
        summary = run_discovery(
            effective,
            window_days=payload.window_days,
            max_candidates=payload.max_candidates,
            max_web_searches=payload.max_web_searches,
            cities=payload.cities,
        )
        final_status = "completed" if summary.status == "completed" else (
            "partially_completed" if summary.status == "partial" else "failed"
        )
        return {
            "final_status": final_status,
            "stage": "discover",
            "message": f"Discovered {summary.counts.accepted_pending} pending candidates",
            "run_id": summary.run_id,
            "result": summary.counts.__dict__,
            "usage": summary.usage.to_dict(),
            "error_message": summary.error_message,
        }

    try:
        job = job_manager.submit(
            job_type="discover", params=payload.model_dump(mode="json"), runner=runner
        )
    except DuplicateJobError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return {"job_id": job.id, "status": job.status, "job": job.to_dict()}


@router.post("/verify", status_code=status.HTTP_202_ACCEPTED)
def start_verify_job(
    payload: VerifyRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
    job_manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    effective = _with_db_path(settings, db_path)

    def runner(ctx: JobContext) -> dict[str, Any]:
        ctx.update(stage="verify", message="Verifying pending triggers against public sources")
        summary = run_verification(
            effective,
            run_id=payload.run_id,
            limit=payload.limit,
            force=payload.force,
        )
        final_status = "completed" if summary.status in {"completed", "empty"} else (
            "partially_completed" if summary.status == "partial" else "failed"
        )
        return {
            "final_status": final_status,
            "stage": "verify",
            "message": f"Verified={summary.counts.verified}, Rejected={summary.counts.rejected}, Review={summary.counts.needs_review}",
            "result": summary.counts.__dict__,
            "usage": {},
            "error_message": summary.error_message,
        }

    try:
        job = job_manager.submit(
            job_type="verify", params=payload.model_dump(mode="json"), runner=runner
        )
    except DuplicateJobError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return {"job_id": job.id, "status": job.status, "job": job.to_dict()}


@router.post("/contacts", status_code=status.HTTP_202_ACCEPTED)
def start_contacts_job(
    payload: ContactsRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
    job_manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    _require_credentials_or_400(settings)
    effective = _with_db_path(settings, db_path)

    def runner(ctx: JobContext) -> dict[str, Any]:
        ctx.update(stage="contacts", message="Researching finance leaders for verified companies")
        summary = run_contact_discovery(
            effective,
            run_id=payload.run_id,
            company_id=payload.company_id,
            limit=payload.limit,
            force=payload.force,
        )
        final_status = "completed" if summary.status in {"completed", "empty"} else (
            "partially_completed" if summary.status == "partial" else "failed"
        )
        return {
            "final_status": final_status,
            "stage": "contacts",
            "message": f"Processed {summary.counts.processed_companies} companies",
            "result": summary.counts.__dict__,
            "usage": summary.usage.to_dict(),
            "error_message": summary.error_message,
        }

    try:
        job = job_manager.submit(
            job_type="contacts", params=payload.model_dump(mode="json"), runner=runner
        )
    except DuplicateJobError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return {"job_id": job.id, "status": job.status, "job": job.to_dict()}


@router.post("/score", status_code=status.HTTP_202_ACCEPTED)
def start_score_job(
    payload: ScoreRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
    job_manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    effective = _with_db_path(settings, db_path)

    def runner(ctx: JobContext) -> dict[str, Any]:
        ctx.update(stage="score", message="Scoring and ranking qualified leads")
        summary = run_lead_scoring(effective, limit=payload.limit)
        return {
            "final_status": "completed",
            "stage": "score",
            "message": f"Scored {summary.eligible_count} eligible companies",
            "result": {
                "eligible_count": summary.eligible_count,
                "ineligible_count": summary.ineligible_count,
                "rule_version": summary.rule_version,
            },
            "usage": {},
        }

    try:
        job = job_manager.submit(
            job_type="score", params=payload.model_dump(mode="json"), runner=runner
        )
    except DuplicateJobError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return {"job_id": job.id, "status": job.status, "job": job.to_dict()}


@router.post("/pipeline", status_code=status.HTTP_202_ACCEPTED)
def start_pipeline_job(
    payload: PipelineRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
    job_manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    _require_credentials_or_400(settings)
    effective = _with_db_path(settings, db_path)

    def runner(ctx: JobContext) -> dict[str, Any]:
        stage_results: dict[str, Any] = {}
        ctx.update(stage="discover", message="Stage 1/4: Running discovery")
        disc = run_discovery(
            effective,
            window_days=payload.window_days,
            max_candidates=payload.max_candidates,
            max_web_searches=payload.max_web_searches,
            cities=payload.cities,
        )
        stage_results["discover"] = disc.counts.__dict__
        if ctx.is_cancel_requested():
            return {
                "final_status": "partially_completed",
                "stage": "discover",
                "message": "Cancelled cooperatively after discovery stage",
                "run_id": disc.run_id,
                "result": stage_results,
                "usage": disc.usage.to_dict(),
            }

        ctx.update(stage="verify", message="Stage 2/4: Verifying triggers", run_id=disc.run_id)
        ver = run_verification(effective, run_id=disc.run_id)
        stage_results["verify"] = ver.counts.__dict__
        if ctx.is_cancel_requested():
            return {
                "final_status": "partially_completed",
                "stage": "verify",
                "message": "Cancelled cooperatively after verification stage",
                "run_id": disc.run_id,
                "result": stage_results,
                "usage": disc.usage.to_dict(),
            }

        total_usage = disc.usage.to_dict()
        if payload.include_contacts:
            ctx.update(stage="contacts", message="Stage 3/4: Finding finance contacts", run_id=disc.run_id)
            cont = run_contact_discovery(effective, run_id=disc.run_id)
            stage_results["contacts"] = cont.counts.__dict__
            for k in ("input_tokens", "output_tokens", "web_search_requests", "api_requests", "retries"):
                total_usage[k] = total_usage.get(k, 0) + cont.usage.to_dict().get(k, 0)
            if ctx.is_cancel_requested():
                return {
                    "final_status": "partially_completed",
                    "stage": "contacts",
                    "message": "Cancelled cooperatively after contact stage",
                    "run_id": disc.run_id,
                    "result": stage_results,
                    "usage": total_usage,
                }

        ctx.update(stage="score", message="Stage 4/4: Scoring qualified leads", run_id=disc.run_id)
        sc = run_lead_scoring(effective)
        stage_results["score"] = {
            "eligible_count": sc.eligible_count,
            "ineligible_count": sc.ineligible_count,
        }
        return {
            "final_status": "completed",
            "stage": "completed",
            "message": f"Pipeline complete ({sc.eligible_count} qualified leads)",
            "run_id": disc.run_id,
            "result": stage_results,
            "usage": total_usage,
        }

    try:
        job = job_manager.submit(
            job_type="pipeline", params=payload.model_dump(mode="json"), runner=runner
        )
    except DuplicateJobError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return {"job_id": job.id, "status": job.status, "job": job.to_dict()}
