"""Search backends. The database dialect selects them: SQLite -> FTS5 + numpy cosine,
PostgreSQL -> tsvector + pgvector. Business logic only sees the interfaces."""

from __future__ import annotations

from sqlalchemy import Engine

from app.config import Settings
from app.search.embeddings import build_embedders
from app.search.indexer import SearchIndexer
from app.search.keyword import KeywordIndex, PostgresKeywordIndex, SqliteKeywordIndex
from app.search.service import SearchService
from app.search.vector_store import NumpyVectorStore, PgVectorStore, VectorStore


def _is_postgres(engine: Engine) -> bool:
    return engine.dialect.name == "postgresql"


def build_keyword_index(engine: Engine) -> KeywordIndex:
    """Keyword index for the engine's dialect."""
    return PostgresKeywordIndex() if _is_postgres(engine) else SqliteKeywordIndex()


def build_vector_store(engine: Engine) -> VectorStore:
    """Vector store for the engine's dialect."""
    return PgVectorStore() if _is_postgres(engine) else NumpyVectorStore()


def ensure_search_schema(engine: Engine) -> None:
    """Create the dialect-specific search structures (FTS5 table and triggers, GIN index, pgvector)."""
    build_keyword_index(engine).ensure_schema(engine)
    build_vector_store(engine).ensure_schema(engine)


def build_indexer(settings: Settings, engine: Engine) -> SearchIndexer:
    """Indexer used by the worker."""
    return SearchIndexer(build_embedders(settings), build_vector_store(engine))


def build_search_service(settings: Settings, engine: Engine) -> SearchService:
    """Search service used by the API."""
    return SearchService(build_keyword_index(engine), build_vector_store(engine), build_embedders(settings))


__all__ = ["SearchIndexer", "SearchService", "build_indexer", "build_search_service", "ensure_search_schema"]
