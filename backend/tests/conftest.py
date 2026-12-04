"""Shared fixtures: every test gets an isolated SQLite file and upload folder under tmp_path."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.ingestion.ocr import OcrEngine
from app.main import create_app
from app.storage.database import init_db, make_engine, make_session_factory


@pytest.fixture(scope="session")
def ocr_engine() -> OcrEngine:
    """Real Tesseract engine from TESSERACT_CMD (env or repo ``.env``) or PATH; skips the test if absent."""
    engine = OcrEngine(Settings().tesseract_cmd)
    if not engine.available:
        pytest.skip("Tesseract is not installed: set TESSERACT_CMD in .env or put tesseract on PATH")
    return engine


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings isolated from the developer's ``.env``."""
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        upload_dir=tmp_path / "uploads",
        queue_backend="db",
        gemini_api_key=None,
        llm_model=None,
        api_key=None,
        job_retry_base_seconds=0,
    )


@pytest.fixture
def session_factory(settings: Settings) -> Iterator[sessionmaker[Session]]:
    """Session factory bound to a fresh, initialised database."""
    engine = make_engine(settings.database_url)
    init_db(engine)
    yield make_session_factory(engine)
    engine.dispose()


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """API test client (runs the app lifespan, so tables exist)."""
    with TestClient(create_app(settings)) as test_client:
        yield test_client
