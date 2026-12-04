"""Health endpoint (unauthenticated)."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, Request

from app.config import Settings
from app.deps import get_app_settings
from app.schemas import HealthResponse
from app.storage.database import check_db

router = APIRouter(tags=["health"])


def tesseract_available(settings: Settings) -> bool:
    """True if the Tesseract binary is configured or on PATH (no process is spawned)."""
    if settings.tesseract_cmd:
        return Path(settings.tesseract_cmd).is_file()
    return shutil.which("tesseract") is not None


@router.get("/health", response_model=HealthResponse)
def health(request: Request, settings: Settings = Depends(get_app_settings)) -> HealthResponse:
    """Report service liveness, database connectivity and which optional features are configured."""
    db_ok = check_db(request.app.state.engine)
    return HealthResponse(
        status="ok" if db_ok else "degraded",
        version=settings.app_version,
        database="ok" if db_ok else "error",
        queue_backend=settings.queue_backend,
        llm_configured=settings.llm_enabled,
        tesseract_available=tesseract_available(settings),
    )
