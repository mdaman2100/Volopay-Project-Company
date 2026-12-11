"""Trigger verification inspection, recheck, and human review endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import Field

from app.api.dependencies import get_app_settings, get_db_path
from app.config import Settings
from app.db import connection_context
from app.schemas import StrictBaseModel
from app.services.dashboard_service import (
    get_verification_detail,
    list_verification_records,
    review_verification_record,
)
from app.services.verification import run_verification

router = APIRouter(prefix="/verification", tags=["verification"])


class VerificationReviewRequest(StrictBaseModel):
    decision: Literal["verified", "rejected", "needs_review"]
    notes: str = Field(min_length=2, max_length=1000)


@router.get("")
def get_verifications(
    status_filter: str | None = Query(
        default=None, alias="status", pattern="^(pending|verified|rejected|needs_review)$"
    ),
    run_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=1000),
    page_size: int = Query(default=25, ge=1, le=100),
    db_path: Path = Depends(get_db_path),
) -> dict[str, Any]:
    return list_verification_records(
        db_path,
        status_filter=status_filter,
        run_id=run_id,
        page=page,
        page_size=page_size,
    )


@router.get("/{trigger_id}")
def get_verification(trigger_id: int, db_path: Path = Depends(get_db_path)) -> dict[str, Any]:
    item = get_verification_detail(db_path, trigger_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Trigger not found")
    return item


@router.post("/{trigger_id}/recheck")
def recheck_trigger(
    trigger_id: int,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    detail = get_verification_detail(db_path, trigger_id)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Trigger not found")
    effective = settings.model_copy(update={"database_path": db_path})
    # Re-verify that specific trigger's run safely (or reset target trigger to pending then run_verification)
    with connection_context(db_path) as conn:
        conn.execute("BEGIN;")
        conn.execute(
            "UPDATE triggers SET verification_status = 'pending' WHERE id = ?;",
            (trigger_id,),
        )
        conn.commit()
    run_verification(effective, run_id=int(detail["run_id"]), limit=50)
    return get_verification_detail(db_path, trigger_id) or {}


@router.post("/{trigger_id}/review")
def review_trigger(
    trigger_id: int,
    payload: VerificationReviewRequest,
    db_path: Path = Depends(get_db_path),
) -> dict[str, Any]:
    try:
        return review_verification_record(
            db_path,
            trigger_id=trigger_id,
            decision=payload.decision,
            notes=payload.notes,
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
