"""Keyword search over ``search_texts``: SQLite FTS5 (local) or PostgreSQL full-text search (production).

User input never reaches the query syntax directly: it is reduced to word tokens. Each
whitespace-separated term becomes a phrase of its tokens (``INV-2024-0042`` -> ``"inv 2024 0042"``)
and terms are OR-ed, so a partial match still ranks, while documents matching more terms rank higher.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, Float, Select, column, func, literal_column, select, table, text
from sqlalchemy.orm import Session

from app.models import SearchText

_TOKEN = re.compile(r"\w+", re.UNICODE)
FIELDS_WEIGHT = 4.0  # a hit in invoice number / parties / line descriptions outranks one in page text
BODY_WEIGHT = 1.0
SNIPPET_START, SNIPPET_END = "«", "»"


@dataclass(frozen=True)
class KeywordHit:
    """One matching invoice with a relevance score (higher is better) and a highlighted snippet."""

    invoice_id: str
    score: float
    snippet: str | None


def query_terms(query: str) -> list[list[str]]:
    """Terms of ``query``, each a list of lower-case word tokens; empty terms dropped."""
    terms = [[t.casefold() for t in _TOKEN.findall(word)] for word in query.split()]
    return [term for term in terms if term]


class KeywordIndex(ABC):
    """Full-text index over the ``search_texts`` table."""

    @abstractmethod
    def ensure_schema(self, engine: Engine) -> None:
        """Create the index structures if missing."""

    @abstractmethod
    def search(self, session: Session, query: str, limit: int, candidates: Select[Any] | None = None) -> list[KeywordHit]:
        """Best matches for ``query`` (restricted to the ``candidates`` invoice ids when given)."""


_fts = table("search_fts", column("rowid"))

_SQLITE_SCHEMA = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5("
    " fields, body, content='search_texts', content_rowid='id', tokenize='unicode61 remove_diacritics 2')",
    "CREATE TRIGGER IF NOT EXISTS search_texts_ai AFTER INSERT ON search_texts BEGIN"
    " INSERT INTO search_fts(rowid, fields, body) VALUES (new.id, new.fields, new.body); END",
    "CREATE TRIGGER IF NOT EXISTS search_texts_ad AFTER DELETE ON search_texts BEGIN"
    " INSERT INTO search_fts(search_fts, rowid, fields, body) VALUES ('delete', old.id, old.fields, old.body); END",
    "CREATE TRIGGER IF NOT EXISTS search_texts_au AFTER UPDATE ON search_texts BEGIN"
    " INSERT INTO search_fts(search_fts, rowid, fields, body) VALUES ('delete', old.id, old.fields, old.body);"
    " INSERT INTO search_fts(rowid, fields, body) VALUES (new.id, new.fields, new.body); END",
)


class SqliteKeywordIndex(KeywordIndex):
    """FTS5 external-content table over ``search_texts``, kept in sync by triggers, ranked by BM25."""

    def ensure_schema(self, engine: Engine) -> None:
        """Create the FTS5 table and its sync triggers."""
        with engine.begin() as conn:
            for statement in _SQLITE_SCHEMA:
                conn.execute(text(statement))

    @staticmethod
    def match_expression(query: str) -> str | None:
        """FTS5 MATCH string: quoted phrases joined by OR (tokens are ``\\w+`` only, so quoting is safe)."""
        terms = query_terms(query)
        return " OR ".join('"' + " ".join(term) + '"' for term in terms) or None

    def search(self, session: Session, query: str, limit: int, candidates: Select[Any] | None = None) -> list[KeywordHit]:
        """BM25 ranking (fields weighted above body) with a snippet from the best-matching column."""
        match = self.match_expression(query)
        if match is None:
            return []
        rank = func.bm25(literal_column("search_fts"), FIELDS_WEIGHT, BODY_WEIGHT)
        snippet = func.snippet(literal_column("search_fts"), -1, SNIPPET_START, SNIPPET_END, " … ", 16)
        stmt = (
            select(SearchText.invoice_id, rank.label("rank"), snippet.label("snippet"))
            .select_from(_fts)
            .join(SearchText, SearchText.id == _fts.c.rowid)
            .where(literal_column("search_fts").op("MATCH")(match))
            .order_by(rank)
            .limit(limit)
        )
        if candidates is not None:
            stmt = stmt.where(SearchText.invoice_id.in_(candidates))
        return [KeywordHit(row.invoice_id, -float(row.rank), row.snippet) for row in session.execute(stmt)]


def _pg_document() -> Any:
    return func.to_tsvector(literal_column("'simple'"), func.coalesce(SearchText.fields, "") + " " + func.coalesce(SearchText.body, ""))


class PostgresKeywordIndex(KeywordIndex):
    """PostgreSQL ``tsvector`` search with a GIN expression index, ranked by ``ts_rank``."""

    def ensure_schema(self, engine: Engine) -> None:
        """Create the GIN index on the same expression the query uses."""
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_search_texts_tsv ON search_texts USING GIN "
                    "(to_tsvector('simple', coalesce(fields, '') || ' ' || coalesce(body, '')))"
                )
            )

    @staticmethod
    def tsquery(query: str) -> str | None:
        """``to_tsquery`` string: tokens of a term joined by ``<->`` (phrase), terms by ``|``."""
        return " | ".join("(" + " <-> ".join(term) + ")" for term in query_terms(query)) or None

    def search(self, session: Session, query: str, limit: int, candidates: Select[Any] | None = None) -> list[KeywordHit]:
        """``ts_rank`` ordering with a ``ts_headline`` snippet."""
        expression = self.tsquery(query)
        if expression is None:
            return []
        tsquery = func.to_tsquery(literal_column("'simple'"), expression)
        score = func.ts_rank(_pg_document(), tsquery, type_=Float)
        headline = func.ts_headline(
            literal_column("'simple'"), SearchText.fields + " " + SearchText.body, tsquery, f"StartSel={SNIPPET_START}, StopSel={SNIPPET_END}, MaxWords=25, MinWords=8"
        )
        stmt = select(SearchText.invoice_id, score.label("score"), headline.label("snippet")).where(_pg_document().op("@@")(tsquery)).order_by(score.desc()).limit(limit)
        if candidates is not None:
            stmt = stmt.where(SearchText.invoice_id.in_(candidates))
        return [KeywordHit(row.invoice_id, float(row.score), row.snippet) for row in session.execute(stmt)]
