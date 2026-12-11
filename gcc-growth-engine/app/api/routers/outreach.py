"""Outreach workspace endpoints (drafts, editing, fact-check, human approval; never auto-sends)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import Field

from app.api.dependencies import get_app_settings, get_db_path
from app.config import Settings
from app.schemas import Channel, StrictBaseModel
from app.services.dashboard_service import (
    create_manual_draft,
    get_draft_detail,
    list_drafts,
)
from app.services.draft_manager import approve_draft, edit_draft, recheck_draft, reject_draft
from app.services.outreach_generator import (
    DEFAULT_OBJECTION_TEXT,
    generate_first_touch_outreach,
    generate_followup_draft,
    generate_objection_draft,
)

router = APIRouter(prefix="/drafts", tags=["outreach"])


class GenerateDraftsRequest(StrictBaseModel):
    company_id: int | None = Field(default=None, ge=1)
    channel: Literal["email", "linkedin"] | None = None
    limit: int = Field(default=5, ge=1, le=15)
    force: bool = False


class ManualDraftRequest(StrictBaseModel):
    company_id: int = Field(ge=1)
    channel: Literal["email", "linkedin"]
    kind: Literal["first", "followup", "objection"] = "first"
    linkedin_subtype: Literal["direct_message", "connection_request"] | None = None
    subject: str | None = Field(default=None, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
    cta: str = Field(default="Manual CTA", min_length=1, max_length=300)
    parent_draft_id: int | None = Field(default=None, ge=1)


class EditDraftRequest(StrictBaseModel):
    subject: str | None = Field(default=None, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
    reason: str = Field(default="manual_edit", min_length=1, max_length=400)


class ReviewDecisionRequest(StrictBaseModel):
    reason: str = Field(min_length=2, max_length=500)


class ObjectionRequest(StrictBaseModel):
    objection_text: str = Field(default=DEFAULT_OBJECTION_TEXT, min_length=3, max_length=500)
    force: bool = False


def _effective_settings(settings: Settings, db_path: Path) -> Settings:
    return settings if settings.database_path == db_path else settings.model_copy(update={"database_path": db_path})


def _require_credentials_or_400(settings: Settings) -> None:
    if not settings.has_ai_credentials():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Anthropic API credentials are not configured. Use manual draft authoring or configure .env.",
        )


@router.get("")
def get_drafts(
    company_id: int | None = Query(default=None, ge=1),
    channel: str | None = Query(default=None, pattern="^(email|linkedin)$"),
    kind: str | None = Query(default=None, pattern="^(first|followup|objection)$"),
    lifecycle_status: str | None = Query(
        default=None, pattern="^(generated|needs_review|approved|rejected)$"
    ),
    include_history: bool = False,
    page: int = Query(default=1, ge=1, le=1000),
    page_size: int = Query(default=25, ge=1, le=100),
    db_path: Path = Depends(get_db_path),
) -> dict[str, Any]:
    return list_drafts(
        db_path,
        company_id=company_id,
        channel=channel,
        kind=kind,
        lifecycle_status=lifecycle_status,
        include_history=include_history,
        page=page,
        page_size=page_size,
    )


@router.get("/{draft_id}")
def get_draft(draft_id: int, db_path: Path = Depends(get_db_path)) -> dict[str, Any]:
    item = get_draft_detail(db_path, draft_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Draft not found")
    return item


@router.post("/generate")
def generate_drafts(
    payload: GenerateDraftsRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    _require_credentials_or_400(settings)
    effective = _effective_settings(settings, db_path)
    ch = Channel(payload.channel) if payload.channel else None
    summary = generate_first_touch_outreach(
        effective,
        company_id=payload.company_id,
        channel=ch,
        limit=payload.limit,
        force=payload.force,
    )
    return {
        "status": summary.status,
        "counts": summary.counts.__dict__,
        "usage": summary.usage.to_dict(),
        "drafts": [d.__dict__ for d in summary.drafts],
        "error_message": summary.error_message,
    }


@router.post("/manual", status_code=status.HTTP_201_CREATED)
def create_draft_manual(
    payload: ManualDraftRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    effective = _effective_settings(settings, db_path)
    try:
        return create_manual_draft(
            effective,
            company_id=payload.company_id,
            channel=payload.channel,
            kind=payload.kind,
            subject=payload.subject,
            body=payload.body,
            cta=payload.cta,
            linkedin_subtype=payload.linkedin_subtype,
            parent_draft_id=payload.parent_draft_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{draft_id}/follow-up")
def create_followup(
    draft_id: int,
    force: bool = False,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    _require_credentials_or_400(settings)
    effective = _effective_settings(settings, db_path)
    try:
        summary = generate_followup_draft(effective, parent_draft_id=draft_id, force=force)
        return {
            "status": summary.status,
            "counts": summary.counts.__dict__,
            "drafts": [d.__dict__ for d in summary.drafts],
        }
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/{draft_id}/objection")
def create_objection(
    draft_id: int,
    payload: ObjectionRequest | None = None,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    _require_credentials_or_400(settings)
    effective = _effective_settings(settings, db_path)
    req = payload or ObjectionRequest()
    try:
        summary = generate_objection_draft(
            effective,
            parent_draft_id=draft_id,
            objection_text=req.objection_text,
            force=req.force,
        )
        return {
            "status": summary.status,
            "counts": summary.counts.__dict__,
            "drafts": [d.__dict__ for d in summary.drafts],
        }
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/{draft_id}/regenerate")
def regenerate_draft(
    draft_id: int,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    _require_credentials_or_400(settings)
    detail = get_draft_detail(db_path, draft_id)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Draft not found")
    effective = _effective_settings(settings, db_path)
    kind = str(detail["kind"])
    if kind == "followup" and detail.get("parent_draft_id"):
        summary = generate_followup_draft(
            effective, parent_draft_id=int(detail["parent_draft_id"]), force=True
        )
    elif kind == "objection" and detail.get("parent_draft_id"):
        summary = generate_objection_draft(
            effective, parent_draft_id=int(detail["parent_draft_id"]), force=True
        )
    else:
        summary = generate_first_touch_outreach(
            effective,
            company_id=int(detail["company_id"]),
            channel=Channel(str(detail["channel"])),
            limit=1,
            force=True,
        )
    return {
        "status": summary.status,
        "counts": summary.counts.__dict__,
        "drafts": [d.__dict__ for d in summary.drafts],
    }


@router.patch("/{draft_id}")
def patch_draft(
    draft_id: int,
    payload: EditDraftRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    effective = _effective_settings(settings, db_path)
    try:
        res = edit_draft(
            effective,
            draft_id=draft_id,
            subject=payload.subject,
            body=payload.body,
            reason=payload.reason,
        )
        new_detail = get_draft_detail(db_path, int(res["draft_id"]))
        return {"edited": res, "draft": new_detail}
    except ValueError as exc:
        code = status.HTTP_404_NOT_FOUND if "not found" in str(exc).lower() else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post("/{draft_id}/fact-check")
def fact_check_existing_draft(
    draft_id: int,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    effective = _effective_settings(settings, db_path)
    try:
        res = recheck_draft(effective, draft_id=draft_id)
        return {"recheck": res, "draft": get_draft_detail(db_path, draft_id)}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/{draft_id}/approve")
def approve_existing_draft(
    draft_id: int,
    payload: ReviewDecisionRequest | None = None,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    effective = _effective_settings(settings, db_path)
    reason = payload.reason if payload else "Human reviewed and approved"
    try:
        res = approve_draft(effective, draft_id=draft_id, reason=reason)
        return {"approval": res, "draft": get_draft_detail(db_path, draft_id)}
    except ValueError as exc:
        code = status.HTTP_404_NOT_FOUND if "not found" in str(exc).lower() else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post("/{draft_id}/reject")
def reject_existing_draft(
    draft_id: int,
    payload: ReviewDecisionRequest,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    effective = _effective_settings(settings, db_path)
    try:
        res = reject_draft(effective, draft_id=draft_id, reason=payload.reason)
        return {"rejection": res, "draft": get_draft_detail(db_path, draft_id)}
    except ValueError as exc:
        code = status.HTTP_404_NOT_FOUND if "not found" in str(exc).lower() else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=str(exc)) from exc
