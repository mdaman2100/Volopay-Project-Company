"""Finance contact intelligence inspection and review endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import Field

from app.api.dependencies import get_db_path
from app.schemas import StrictBaseModel
from app.services.dashboard_service import (
    get_contact_detail,
    list_contacts,
    review_contact_record,
)

router = APIRouter(prefix="/contacts", tags=["contacts"])


class ContactReviewRequest(StrictBaseModel):
    decision: Literal["approved", "rejected", "pending"]
    notes: str = Field(min_length=2, max_length=1000)


@router.get("")
def get_contacts(
    confidence: str | None = Query(default=None, pattern="^(high|medium|low|not_found)$"),
    review_status: str | None = Query(default=None, pattern="^(pending|approved|rejected)$"),
    company_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=1000),
    page_size: int = Query(default=25, ge=1, le=100),
    db_path: Path = Depends(get_db_path),
) -> dict[str, Any]:
    return list_contacts(
        db_path,
        confidence=confidence,
        review_status=review_status,
        company_id=company_id,
        page=page,
        page_size=page_size,
    )


@router.get("/{contact_id}")
def get_contact(contact_id: int, db_path: Path = Depends(get_db_path)) -> dict[str, Any]:
    item = get_contact_detail(db_path, contact_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found")
    return item


@router.post("/{contact_id}/review")
def review_contact(
    contact_id: int,
    payload: ContactReviewRequest,
    db_path: Path = Depends(get_db_path),
) -> dict[str, Any]:
    try:
        return review_contact_record(
            db_path,
            contact_id=contact_id,
            decision=payload.decision,
            notes=payload.notes,
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
