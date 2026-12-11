"""Exports and non-sensitive settings status endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Response
from fastapi.responses import PlainTextResponse

from app.api.dependencies import get_app_settings, get_db_path
from app.config import Settings
from app.services.dashboard_service import build_leads_csv_string, get_settings_status
from app.services.exporter import export_outreach_drafts

router = APIRouter(tags=["exports-and-settings"])


@router.get("/exports/leads.csv")
def export_leads_csv(db_path: Path = Depends(get_db_path)) -> Response:
    csv_text = build_leads_csv_string(db_path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="gcc_verified_leads_{stamp}.csv"'
        },
    )


@router.get("/exports/outreach.csv")
def export_outreach_csv(
    include_unapproved: bool = False,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    effective = settings if settings.database_path == db_path else settings.model_copy(update={"database_path": db_path})
    res = export_outreach_drafts(effective, include_unapproved=include_unapproved)
    csv_text = res.csv_path.read_text(encoding="utf-8")
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{res.csv_path.name}"'
        },
    )


@router.get("/exports/outreach.md")
def export_outreach_md(
    include_unapproved: bool = False,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    effective = settings if settings.database_path == db_path else settings.model_copy(update={"database_path": db_path})
    res = export_outreach_drafts(effective, include_unapproved=include_unapproved)
    md_text = res.markdown_path.read_text(encoding="utf-8")
    return PlainTextResponse(
        content=md_text,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{res.markdown_path.name}"'
        },
    )


@router.get("/settings/status")
def settings_status(
    response: Response,
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    return get_settings_status(db_path, settings)
