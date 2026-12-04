"""Pydantic request/response schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel


class ErrorBody(BaseModel):
    """Machine-readable error detail."""

    code: str
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    """Envelope used by every non-2xx response."""

    error: ErrorBody


class HealthResponse(BaseModel):
    """Service health and configuration summary (never exposes secrets)."""

    status: Literal["ok", "degraded"]
    version: str
    database: Literal["ok", "error"]
    queue_backend: str
    llm_configured: bool
    tesseract_available: bool
