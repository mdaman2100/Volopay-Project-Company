"""FastAPI dependencies and request-safety helpers."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request, status

from app.config import Settings
from app.services.job_manager import JobManager


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db_path(request: Request) -> Path:
    return request.app.state.db_path


def get_job_manager(request: Request) -> JobManager:
    return request.app.state.job_manager


def allowed_local_hosts(settings: Settings) -> set[str]:
    return {"127.0.0.1", "localhost", "testserver", settings.app_host.lower()}


def validate_same_origin_request(request: Request, settings: Settings) -> None:
    """Enforce Host, Origin/Referer, Sec-Fetch-Site, and CSRF checks on mutations."""
    allowed = allowed_local_hosts(settings)
    host_header = (request.headers.get("host") or "").split(":")[0].strip().lower()
    if host_header and host_header not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden Host header",
        )

    if request.method in {"POST", "PATCH", "PUT", "DELETE"}:
        sec_fetch = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if sec_fetch and sec_fetch not in {"same-origin", "none"}:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cross-site request blocked",
            )

        origin = request.headers.get("origin")
        referer = request.headers.get("referer")
        source_url = origin or referer
        if source_url:
            parsed = urlparse(source_url)
            src_host = (parsed.hostname or "").lower()
            if src_host not in allowed:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Cross-origin mutation blocked",
                )

        # If request carries browser Origin/Referer or Cookie, require custom header or matching CSRF token
        has_cookie = bool(request.headers.get("cookie"))
        if origin or referer or has_cookie:
            xhr_hdr = request.headers.get("x-requested-with")
            csrf_hdr = request.headers.get("x-csrf-token")
            csrf_cookie = request.cookies.get("gcc_csrf")
            valid_csrf = bool(csrf_hdr and csrf_cookie and csrf_hdr == csrf_cookie)
            if xhr_hdr != "XMLHttpRequest" and not valid_csrf:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Missing CSRF protection header",
                )
