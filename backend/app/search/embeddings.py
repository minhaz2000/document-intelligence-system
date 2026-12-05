"""Text embeddings: Google Gemini when configured, a pure-numpy hashing vectorizer otherwise.

Every embedder exposes a ``model`` id that is stored with each vector; vectors are only ever compared
with vectors of the same id. All vectors are float32 and L2-normalised, so cosine similarity is a dot
product.
"""

from __future__ import annotations

import logging
import math
import re
import time
import zlib
from collections.abc import Callable
from typing import Any, Literal, Protocol

import numpy as np

from app.config import Settings
from app.extraction.llm_extractor import is_retryable

logger = logging.getLogger(__name__)

Task = Literal["document", "query"]
_TOKEN = re.compile(r"\w+", re.UNICODE)
GEMINI_BATCH = 100  # max texts per embed_content call


class EmbeddingError(Exception):
    """Embedding failed (after retries); callers fall back or skip."""


class Embedder(Protocol):
    """Turns texts into unit-length float32 vectors of shape ``(len(texts), dim)``."""

    model: str

    def embed(self, texts: list[str], task: Task) -> np.ndarray:
        """Embed ``texts`` for storage (``document``) or for searching (``query``)."""
        ...


def normalize_rows(matrix: np.ndarray) -> np.ndarray:
    """Scale each row to unit length (zero rows stay zero)."""
    matrix = np.asarray(matrix, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms == 0, 1.0, norms)


class HashingEmbedder:
    """Signed feature hashing of words, word bigrams and character trigrams, with sublinear term weights.

    Needs no model or network, so semantic search works offline. It captures lexical and sub-word
    overlap (``"bolt"`` ~ ``"bolts"``), not meaning; Gemini embeddings do that when a key is set.
    """

    def __init__(self, dim: int = 2048) -> None:
        self.dim = dim
        self.model = f"hashing-v1-{dim}"

    def _features(self, text: str) -> list[tuple[str, float]]:
        words = [w.casefold() for w in _TOKEN.findall(text)]
        features: list[tuple[str, float]] = [(f"w:{w}", 1.0) for w in words]
        features += [(f"b:{a} {b}", 0.5) for a, b in zip(words, words[1:])]
        for word in words:
            padded = f"#{word}#"
            features += [(f"c:{padded[i:i + 3]}", 0.25) for i in range(len(padded) - 2)]
        return features

    def _vector(self, text: str) -> np.ndarray:
        vector = np.zeros(self.dim, dtype=np.float64)
        for feature, weight in self._features(text):
            digest = zlib.crc32(feature.encode("utf-8"))  # stable across processes, unlike hash()
            vector[digest % self.dim] += weight if digest & 0x80000000 else -weight
        return np.sign(vector) * np.log1p(np.abs(vector))

    def embed(self, texts: list[str], task: Task) -> np.ndarray:
        """Hash each text (the task makes no difference here)."""
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return normalize_rows(np.stack([self._vector(text) for text in texts]))


class GeminiEmbedder:
    """Gemini embeddings via google-genai, retried with exponential backoff on transient errors."""

    def __init__(
        self,
        model: str,
        dim: int,
        client: Any | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 60.0,
        max_retries: int = 3,
        retry_base_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        from google.genai import types  # imported lazily: not needed in hashing-only mode

        if client is None:
            from google import genai

            client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=int(timeout_seconds * 1000)))
        self._client = client
        self._types = types
        self._name = model
        self.dim = dim
        self.model = f"{model}@{dim}"  # the dimension is part of the id: different sizes never mix
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds
        self._sleep = sleep

    def _call(self, texts: list[str], task: Task) -> list[list[float]]:
        config = self._types.EmbedContentConfig(
            task_type="RETRIEVAL_QUERY" if task == "query" else "RETRIEVAL_DOCUMENT",
            output_dimensionality=self.dim,
        )
        last: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                response = self._client.models.embed_content(model=self._name, contents=texts, config=config)
                vectors = [list(e.values or []) for e in response.embeddings or []]
                if len(vectors) != len(texts) or any(len(v) != self.dim for v in vectors):
                    raise ValueError(f"expected {len(texts)} vectors of size {self.dim}")
                return vectors
            except Exception as exc:  # SDK, network and shape errors all end up here
                last = exc
                if not is_retryable(exc):
                    break
                logger.warning("Embedding attempt %d/%d failed: %s", attempt, self.max_retries, exc)
                if attempt < self.max_retries:
                    self._sleep(self.retry_base_seconds * 2 ** (attempt - 1))
        raise EmbeddingError(f"{type(last).__name__}: {str(last)[:300]}") from last

    def embed(self, texts: list[str], task: Task) -> np.ndarray:
        """Embed in batches of ``GEMINI_BATCH``; raise ``EmbeddingError`` on failure."""
        rows: list[list[float]] = []
        for start in range(0, len(texts), GEMINI_BATCH):
            rows += self._call(texts[start:start + GEMINI_BATCH], task)
        if not rows:
            return np.zeros((0, self.dim), dtype=np.float32)
        return normalize_rows(np.array(rows, dtype=np.float32))


def build_embedders(settings: Settings) -> list[Embedder]:
    """Embedders in order of preference: Gemini (when key and model are set), then hashing (always)."""
    embedders: list[Embedder] = []
    if settings.gemini_api_key and settings.embedding_model:
        embedders.append(
            GeminiEmbedder(
                settings.embedding_model,
                settings.embedding_dim,
                api_key=settings.gemini_api_key,
                timeout_seconds=settings.llm_timeout_seconds,
                max_retries=settings.llm_max_retries,
                retry_base_seconds=settings.llm_retry_base_seconds,
            )
        )
    embedders.append(HashingEmbedder(settings.hashing_dim))
    return embedders


def cosine_top_k(query: np.ndarray, matrix: np.ndarray, k: int) -> list[tuple[int, float]]:
    """Indices and scores of the ``k`` rows of ``matrix`` most similar to unit vector ``query``."""
    if matrix.size == 0 or k <= 0:
        return []
    scores = matrix @ query
    k = min(k, len(scores))
    top = np.argpartition(-scores, k - 1)[:k]
    ordered = top[np.argsort(-scores[top], kind="stable")]
    return [(int(i), float(scores[i])) for i in ordered if math.isfinite(float(scores[i]))]
