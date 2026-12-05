"""FastAPI dependencies: settings, DB session, queue, storage, search and optional API-key auth."""

from __future__ import annotations

import secrets
from collections.abc import Iterator

from fastapi import Request, Security
from fastapi.security import APIKeyHeader
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import AppError
from app.queue import JobQueue
from app.search import SearchService
from app.storage.files import FileStorage

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def get_app_settings(request: Request) -> Settings:
    """Settings bound to the running app."""
    return request.app.state.settings


def get_session(request: Request) -> Iterator[Session]:
    """One database session per request (routes commit explicitly)."""
    with request.app.state.session_factory() as session:
        yield session


def get_queue(request: Request) -> JobQueue:
    """The app's job queue."""
    return request.app.state.queue


def get_storage(request: Request) -> FileStorage:
    """The app's upload storage."""
    return request.app.state.file_storage


def get_search(request: Request) -> SearchService:
    """The app's search service."""
    return request.app.state.search


def require_api_key(request: Request, provided: str | None = Security(_api_key_header)) -> None:
    """Enforce ``X-API-Key`` only when ``API_KEY`` is configured."""
    expected = request.app.state.settings.api_key
    if expected is None:
        return
    if provided is None or not secrets.compare_digest(provided, expected):
        raise AppError(401, "UNAUTHORIZED", "Missing or invalid X-API-Key header")
