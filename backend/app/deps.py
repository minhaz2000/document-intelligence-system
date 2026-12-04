"""FastAPI dependencies: settings and optional API-key auth."""

from __future__ import annotations

import secrets

from fastapi import Request, Security
from fastapi.security import APIKeyHeader

from app.config import Settings
from app.errors import AppError

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def get_app_settings(request: Request) -> Settings:
    """Settings bound to the running app."""
    return request.app.state.settings


def require_api_key(request: Request, provided: str | None = Security(_api_key_header)) -> None:
    """Enforce ``X-API-Key`` only when ``API_KEY`` is configured."""
    expected = request.app.state.settings.api_key
    if expected is None:
        return
    if provided is None or not secrets.compare_digest(provided, expected):
        raise AppError(401, "UNAUTHORIZED", "Missing or invalid X-API-Key header")
