"""Vector store interface. Vectors always live in ``embeddings.vector`` as float32 bytes (portable);
``NumpyVectorStore`` searches them with numpy, ``PgVectorStore`` mirrors them into a pgvector column
and lets PostgreSQL rank them.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import numpy as np
from sqlalchemy import Engine, Float, Select, bindparam, cast, column, select, table, text
from sqlalchemy.orm import Session
from sqlalchemy.types import UserDefinedType

from app.models import Embedding
from app.search.embeddings import cosine_top_k

SCAN_BATCH = 5000  # vectors loaded per step by the numpy scan


class VectorStore(ABC):
    """Stores invoice vectors and finds the nearest ones for a query vector."""

    def ensure_schema(self, engine: Engine) -> None:
        """Create backend-specific tables or indexes (nothing by default)."""

    def add(self, session: Session, *, document_id: str, invoice_id: str, segment_index: int, model: str, vector: np.ndarray, content_hash: str) -> Embedding:
        """Persist one unit-length vector for ``invoice_id``."""
        vector = np.asarray(vector, dtype=np.float32)
        row = Embedding(document_id=document_id, invoice_id=invoice_id, segment_index=segment_index, model=model, dim=int(vector.shape[0]), vector=vector.tobytes(), content_hash=content_hash)
        session.add(row)
        session.flush()
        return row

    def has_vectors(self, session: Session, model: str) -> bool:
        """True when at least one vector of ``model`` exists."""
        return session.scalar(select(Embedding.id).where(Embedding.model == model).limit(1)) is not None

    @abstractmethod
    def search(self, session: Session, model: str, query: np.ndarray, limit: int, candidates: Select[Any] | None = None) -> list[tuple[str, float]]:
        """``(invoice_id, cosine similarity)`` of the best matches, best first. ``candidates`` is a
        select of invoice ids that restricts the search (structured filters)."""


class NumpyVectorStore(VectorStore):
    """Brute-force cosine search in numpy, scanning vectors in batches (bounded memory)."""

    def search(self, session: Session, model: str, query: np.ndarray, limit: int, candidates: Select[Any] | None = None) -> list[tuple[str, float]]:
        """Keep a running top-``limit`` over all stored vectors of ``model``."""
        stmt = select(Embedding.invoice_id, Embedding.vector).where(Embedding.model == model, Embedding.invoice_id.is_not(None))
        if candidates is not None:
            stmt = stmt.where(Embedding.invoice_id.in_(candidates))
        query = np.asarray(query, dtype=np.float32)
        best: list[tuple[str, float]] = []
        for batch in session.execute(stmt.execution_options(yield_per=SCAN_BATCH)).partitions():
            ids = [row[0] for row in batch]
            matrix = np.stack([np.frombuffer(row[1], dtype=np.float32) for row in batch])
            best += [(ids[i], score) for i, score in cosine_top_k(query, matrix, limit)]
            best = sorted(best, key=lambda item: -item[1])[:limit]
        return best


class _PgVector(UserDefinedType[Any]):
    """The pgvector ``vector`` type (only used in SQL expressions)."""

    cache_ok = True

    def get_col_spec(self, **_: Any) -> str:
        return "vector"


_vectors = table("embedding_vectors", column("embedding_id"), column("invoice_id"), column("model"), column("vec", _PgVector()))


def _literal(vector: np.ndarray) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in np.asarray(vector, dtype=np.float32)) + "]"


class PgVectorStore(VectorStore):
    """PostgreSQL + pgvector: the vector is mirrored into ``embedding_vectors.vec`` and ranked with the
    cosine-distance operator ``<=>``. Untyped ``vector`` columns allow different models' sizes."""

    def ensure_schema(self, engine: Engine) -> None:
        """Enable pgvector and create the mirror table."""
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS embedding_vectors ("
                    " embedding_id INTEGER PRIMARY KEY REFERENCES embeddings(id) ON DELETE CASCADE,"
                    " invoice_id VARCHAR(36), model VARCHAR(100) NOT NULL, vec vector NOT NULL)"
                )
            )
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_embedding_vectors_model ON embedding_vectors (model)"))

    def add(self, session: Session, *, document_id: str, invoice_id: str, segment_index: int, model: str, vector: np.ndarray, content_hash: str) -> Embedding:
        """Store the portable row, then its pgvector mirror."""
        row = super().add(session, document_id=document_id, invoice_id=invoice_id, segment_index=segment_index, model=model, vector=vector, content_hash=content_hash)
        session.execute(
            text("INSERT INTO embedding_vectors (embedding_id, invoice_id, model, vec) VALUES (:id, :invoice_id, :model, CAST(:vec AS vector))"),
            {"id": row.id, "invoice_id": invoice_id, "model": model, "vec": _literal(vector)},
        )
        return row

    def search(self, session: Session, model: str, query: np.ndarray, limit: int, candidates: Select[Any] | None = None) -> list[tuple[str, float]]:
        """Order by cosine distance in the database."""
        distance = _vectors.c.vec.op("<=>", return_type=Float)(cast(bindparam("query", _literal(query)), _PgVector()))
        stmt = select(_vectors.c.invoice_id, (1 - distance).label("score")).where(_vectors.c.model == model).order_by(distance).limit(limit)
        if candidates is not None:
            stmt = stmt.where(_vectors.c.invoice_id.in_(candidates))
        return [(row.invoice_id, float(row.score)) for row in session.execute(stmt)]
