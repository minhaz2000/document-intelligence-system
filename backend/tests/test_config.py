"""Settings parsing."""

from __future__ import annotations

import pytest

from app.config import Settings


def test_defaults_without_env_file() -> None:
    settings = Settings(_env_file=None)
    assert settings.max_file_size_bytes == 50 * 1024 * 1024
    assert settings.queue_backend == "db"
    assert settings.validation_tolerance == 0.01
    assert settings.llm_enabled is False


def test_blank_env_values_are_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "  ")
    settings = Settings(_env_file=None)
    assert settings.api_key is None
    assert settings.gemini_api_key is None


def test_llm_enabled_needs_key_and_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert Settings(_env_file=None).llm_enabled is False
    monkeypatch.setenv("LLM_MODEL", "some-model")
    assert Settings(_env_file=None).llm_enabled is True


def test_invalid_queue_backend_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QUEUE_BACKEND", "kafka")
    with pytest.raises(ValueError):
        Settings(_env_file=None)
