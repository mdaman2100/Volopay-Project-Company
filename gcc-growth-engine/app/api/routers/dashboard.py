"""Dashboard overview endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import get_app_settings, get_db_path
from app.config import Settings
from app.services.dashboard_service import (
    get_dashboard_activity,
    get_dashboard_funnel,
    get_dashboard_summary,
)

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/summary")
def dashboard_summary(
    db_path: Path = Depends(get_db_path),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    return get_dashboard_summary(db_path, settings)


@router.get("/funnel")
def dashboard_funnel(db_path: Path = Depends(get_db_path)) -> dict[str, Any]:
    return get_dashboard_funnel(db_path)


@router.get("/activity")
def dashboard_activity(
    limit: int = Query(default=20, ge=1, le=100),
    db_path: Path = Depends(get_db_path),
) -> dict[str, Any]:
    return get_dashboard_activity(db_path, limit=limit)
