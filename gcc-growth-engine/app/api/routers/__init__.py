"""Versioned v1 FastAPI routers."""

from fastapi import APIRouter

from app.api.routers import (
    companies,
    contacts,
    dashboard,
    exports,
    jobs,
    outreach,
    research,
    verification,
)

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(dashboard.router)
api_v1_router.include_router(research.router)
api_v1_router.include_router(companies.router)
api_v1_router.include_router(verification.router)
api_v1_router.include_router(contacts.router)
api_v1_router.include_router(outreach.router)
api_v1_router.include_router(jobs.router)
api_v1_router.include_router(exports.router)
