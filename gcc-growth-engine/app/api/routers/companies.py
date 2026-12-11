"""Company leads, evidence, contacts, and score endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.dependencies import get_db_path
from app.services.dashboard_service import (
    get_company_contacts,
    get_company_detail,
    get_company_evidence,
    get_company_score,
    list_companies,
)

router = APIRouter(prefix="/companies", tags=["companies"])


@router.get("")
def get_companies(
    q: str | None = Query(default=None, max_length=120),
    city: str | None = Query(default=None, max_length=100),
    min_score: int | None = Query(default=None, ge=0, le=8),
    priority: str | None = Query(default=None, pattern="^(High|Medium|Low)$"),
    verification_status: str | None = Query(
        default=None, pattern="^(pending|verified|rejected|needs_review)$"
    ),
    contact_confidence: str | None = Query(
        default=None, pattern="^(high|medium|low|not_found)$"
    ),
    sort_by: str = Query(default="score", pattern="^(score|name|event_date|city|id)$"),
    sort_dir: str = Query(default="desc", pattern="^(asc|desc)$"),
    page: int = Query(default=1, ge=1, le=1000),
    page_size: int = Query(default=20, ge=1, le=100),
    db_path: Path = Depends(get_db_path),
) -> dict[str, Any]:
    return list_companies(
        db_path,
        q=q,
        city=city,
        min_score=min_score,
        priority=priority,
        verification_status=verification_status,
        contact_confidence=contact_confidence,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        page_size=page_size,
    )


@router.get("/{company_id}")
def get_company(company_id: int, db_path: Path = Depends(get_db_path)) -> dict[str, Any]:
    detail = get_company_detail(db_path, company_id)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found")
    return detail


@router.get("/{company_id}/evidence")
def company_evidence(company_id: int, db_path: Path = Depends(get_db_path)) -> dict[str, Any]:
    ev = get_company_evidence(db_path, company_id)
    if ev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found")
    return ev


@router.get("/{company_id}/contacts")
def company_contacts(company_id: int, db_path: Path = Depends(get_db_path)) -> dict[str, Any]:
    res = get_company_contacts(db_path, company_id)
    if res is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found")
    return res


@router.get("/{company_id}/score")
def company_score(company_id: int, db_path: Path = Depends(get_db_path)) -> dict[str, Any]:
    if get_company_evidence(db_path, company_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found")
    sc = get_company_score(db_path, company_id)
    return {"company_id": company_id, "score": sc}
