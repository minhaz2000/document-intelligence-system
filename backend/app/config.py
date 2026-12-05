"""Application settings loaded from environment variables and the repo-root ``.env`` file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"


class Settings(BaseSettings):
    """All runtime configuration. Every field can be overridden by an env var of the same name."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Document Intelligence System"
    app_version: str = "0.1.0"

    # Storage
    database_url: str = f"sqlite:///{(BACKEND_ROOT / 'var' / 'app.db').as_posix()}"
    upload_dir: Path = BACKEND_ROOT / "var" / "uploads"
    max_file_size_mb: int = Field(default=50, gt=0)

    # Queue
    queue_backend: Literal["db", "rq"] = "db"
    redis_url: str = "redis://localhost:6379/0"
    job_max_attempts: int = Field(default=3, ge=1)
    job_retry_base_seconds: float = Field(default=5.0, ge=0)
    job_stale_seconds: int = Field(default=300, gt=0)
    worker_poll_interval: float = Field(default=2.0, gt=0)

    # OCR / ingestion
    tesseract_cmd: str | None = None
    ocr_text_threshold: int = Field(default=30, ge=0)
    ocr_dpi: int = Field(default=300, gt=0)

    # LLM / embeddings (model names come only from the environment)
    gemini_api_key: str | None = None
    llm_model: str | None = None
    embedding_model: str | None = None
    llm_max_retries: int = Field(default=3, ge=1)
    llm_retry_base_seconds: float = Field(default=1.0, ge=0)
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_max_chunk_chars: int = Field(default=30000, ge=1000)  # segment text above this is split into several calls
    embedding_dim: int = Field(default=768, ge=8, le=3072)  # Gemini output_dimensionality
    hashing_dim: int = Field(default=2048, ge=64)  # offline hashing-vectorizer size

    # Search
    search_default_limit: int = Field(default=20, ge=1, le=200)

    # Validation
    validation_tolerance: float = Field(default=0.01, ge=0)
    low_confidence_threshold: float = Field(default=0.6, ge=0, le=1)
    validation_max_amount: float = Field(default=1e12, gt=0)  # larger amounts are reported as absurd

    # API
    api_key: str | None = None
    cors_origins: list[str] = ["http://localhost:3000"]

    @field_validator("tesseract_cmd", "gemini_api_key", "llm_model", "embedding_model", "api_key", mode="before")
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        """Treat empty strings from ``.env`` (e.g. ``API_KEY=``) as unset."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def max_file_size_bytes(self) -> int:
        """Maximum accepted upload size in bytes."""
        return self.max_file_size_mb * 1024 * 1024

    @property
    def llm_enabled(self) -> bool:
        """True when both an API key and a model name are configured."""
        return bool(self.gemini_api_key and self.llm_model)


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()
