"""FastAPI application foundation, security middleware, and dashboard serving."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.dependencies import validate_same_origin_request
from app.api.routers import api_v1_router
from app.config import BASE_DIR, Settings, get_settings
from app.db import check_db_health, init_db
from app.logging_config import configure_logging, get_logger
from app.services.job_manager import JobManager

logger = get_logger(__name__)

STATIC_DIR = BASE_DIR / "app" / "static"
MAX_REQUEST_BYTES = 1_048_576  # 1 MB cap
CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()
    STATIC_DIR.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        active_settings: Settings = application.state.settings
        configure_logging(active_settings.log_level)
        logger.info(
            "Starting GCC Growth Engine (env=%s)",
            active_settings.app_env,
            extra={"stage": "startup"},
        )
        schema_version = init_db(application.state.db_path)
        application.state.job_manager = JobManager(
            application.state.db_path, active_settings
        )
        application.state.job_manager.mark_interrupted_on_startup()
        logger.info(
            "Database initialized (schema_version=%s)",
            schema_version,
            extra={"stage": "database"},
        )
        yield
        application.state.job_manager.shutdown()
        logger.info("Shutting down GCC Growth Engine", extra={"stage": "shutdown"})

    application = FastAPI(
        title="GCC Growth Engine",
        description="Local-first growth intelligence MVP for Indian GCC finance outreach.",
        version="0.6.0",
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.db_path = resolved_settings.database_path
    application.state.job_manager = JobManager(
        resolved_settings.database_path, resolved_settings
    )

    @application.middleware("http")
    async def security_and_limits_middleware(request: Request, call_next: object) -> Response:
        active_settings: Settings = request.app.state.settings

        # 1. Request size check via Content-Length and body streaming cap
        content_len = request.headers.get("content-length")
        if content_len and content_len.isdigit() and int(content_len) > MAX_REQUEST_BYTES:
            return JSONResponse(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                content={"detail": "Request payload exceeds 1 MB limit"},
            )
        if request.method in {"POST", "PATCH", "PUT"}:
            body_bytes = await request.body()
            if len(body_bytes) > MAX_REQUEST_BYTES:
                return JSONResponse(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    content={"detail": "Request payload exceeds 1 MB limit"},
                )

        # 2. Local Host, Origin/Referer, and CSRF checks
        try:
            validate_same_origin_request(request, active_settings)
        except HTTPException as exc:
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail},
            )

        response: Response = await call_next(request)  # type: ignore[operator]
        response.headers["Content-Security-Policy"] = CSP_HEADER
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": str(exc.detail)},
        )

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        logger.error(
            "Unhandled request error on %s: %s",
            request.url.path,
            type(exc).__name__,
            extra={"stage": "http"},
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error"},
        )

    application.include_router(api_v1_router)
    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    def _serve_dashboard(request: Request) -> FileResponse:
        index_file = STATIC_DIR / "index.html"
        resp = FileResponse(str(index_file), media_type="text/html; charset=utf-8")
        if "gcc_csrf" not in request.cookies:
            resp.set_cookie(
                key="gcc_csrf",
                value=secrets.token_urlsafe(24),
                httponly=False,
                samesite="strict",
                path="/",
            )
        return resp

    @application.get("/", tags=["status"])
    async def root(request: Request) -> Response:
        accept = (request.headers.get("accept") or "").lower()
        index_file = STATIC_DIR / "index.html"
        if "text/html" in accept and index_file.is_file():
            return _serve_dashboard(request)
        active_settings: Settings = request.app.state.settings
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "service": "GCC Growth Engine",
                "phase": "phase-6-dashboard",
                "status": "ok",
                "app_env": active_settings.app_env,
                "health": "/health",
                "dashboard": "/dashboard",
            },
        )

    @application.get("/dashboard", tags=["dashboard-ui"])
    async def dashboard_page(request: Request) -> Response:
        index_file = STATIC_DIR / "index.html"
        if not index_file.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dashboard UI not found")
        return _serve_dashboard(request)

    @application.get("/health", tags=["health"])
    async def health(request: Request) -> JSONResponse:
        active_settings: Settings = request.app.state.settings
        healthy, schema_version, _reason = check_db_health(request.app.state.db_path)
        if not healthy:
            logger.warning(
                "Health check failed: database unavailable",
                extra={"stage": "health"},
            )
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "status": "error",
                    "app_env": active_settings.app_env,
                    "database": "error",
                    "detail": "Database unavailable",
                },
            )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "status": "ok",
                "app_env": active_settings.app_env,
                "database": "ok",
                "schema_version": schema_version,
            },
        )

    return application


app = create_app()


if __name__ == "__main__":
    cfg = get_settings()
    uvicorn.run(
        "app.main:app",
        host=cfg.app_host,
        port=cfg.app_port,
        reload=False,
    )
