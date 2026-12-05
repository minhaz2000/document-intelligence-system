"""Search across invoices: keyword (full-text + structured filters), semantic (cosine over embeddings)
and hybrid (reciprocal rank fusion of both lists)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, Select, select
from sqlalchemy.orm import Session

from app.extraction.normalize import normalize_supplier
from app.models import Document, DocumentStatus, Invoice
from app.schemas import SearchHit, SearchMode, SearchResponse
from app.search.embeddings import Embedder, EmbeddingError
from app.search.keyword import KeywordHit, KeywordIndex
from app.search.vector_store import VectorStore

RRF_K = 60  # standard reciprocal-rank-fusion constant
CANDIDATE_FACTOR = 3  # each list contributes this many times the requested results to the fusion
MIN_CANDIDATES = 50


@dataclass(frozen=True)
class InvoiceFilters:
    """Structured filters shared by the document list and search."""

    status: DocumentStatus | None = None
    needs_review: bool | None = None
    file_type: str | None = None
    supplier: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    amount_min: Decimal | None = None
    amount_max: Decimal | None = None

    def invoice_conditions(self) -> list[ColumnElement[bool]]:
        """Conditions on ``Invoice`` columns (supplier, date range, total range)."""
        conditions: list[ColumnElement[bool]] = []
        supplier = normalize_supplier(self.supplier)
        if supplier:
            conditions.append(Invoice.supplier_norm.contains(supplier, autoescape=True))
        if self.date_from is not None:
            conditions.append(Invoice.invoice_date >= self.date_from)
        if self.date_to is not None:
            conditions.append(Invoice.invoice_date <= self.date_to)
        if self.amount_min is not None:
            conditions.append(Invoice.total >= self.amount_min)
        if self.amount_max is not None:
            conditions.append(Invoice.total <= self.amount_max)
        return conditions

    def document_conditions(self) -> list[ColumnElement[bool]]:
        """Conditions on ``Document`` columns (status, file type)."""
        conditions: list[ColumnElement[bool]] = []
        if self.status is not None:
            conditions.append(Document.status == self.status)
        if self.file_type:
            conditions.append(Document.file_type == self.file_type.lower())
        return conditions

    def candidate_invoices(self) -> Select[Any] | None:
        """Select of matching invoice ids, or None when no filter is set (search everything)."""
        conditions = self.invoice_conditions() + self.document_conditions()
        if self.needs_review is not None:
            conditions.append(Invoice.needs_review.is_(self.needs_review))
        if not conditions:
            return None
        return select(Invoice.id).join(Document, Invoice.document_id == Document.id).where(*conditions)


def reciprocal_rank_fusion(*rankings: list[str], k: int = RRF_K) -> list[tuple[str, float]]:
    """Fuse ranked id lists: score = sum of 1 / (k + rank). Best first, ties keep first-seen order."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: -pair[1])


class SearchService:
    """Runs keyword, semantic and hybrid searches and shapes the results."""

    def __init__(self, keyword_index: KeywordIndex, vector_store: VectorStore, embedders: list[Embedder]) -> None:
        self.keyword_index = keyword_index
        self.vector_store = vector_store
        self.embedders = embedders

    def semantic(self, session: Session, query: str, limit: int, candidates: Select[Any] | None) -> tuple[list[tuple[str, float]], str | None]:
        """Cosine search with the first embedder that has stored vectors and can embed the query
        (Gemini, else hashing). Returns the hits (similarity > 0) and the model used."""
        for embedder in self.embedders:
            if not self.vector_store.has_vectors(session, embedder.model):
                continue
            try:
                vector = embedder.embed([query], "query")[0]
            except EmbeddingError:
                continue
            hits = self.vector_store.search(session, embedder.model, vector, limit, candidates)
            return [(invoice_id, score) for invoice_id, score in hits if score > 0], embedder.model
        return [], None

    def search(self, session: Session, query: str, mode: SearchMode, filters: InvoiceFilters, limit: int) -> SearchResponse:
        """Search invoices matching ``query`` and ``filters``."""
        candidates = filters.candidate_invoices()
        pool = limit if mode != "hybrid" else max(limit * CANDIDATE_FACTOR, MIN_CANDIDATES)
        keyword: list[KeywordHit] = []
        semantic: list[tuple[str, float]] = []
        model = None
        if mode in ("keyword", "hybrid"):
            keyword = self.keyword_index.search(session, query, pool, candidates)
        if mode in ("semantic", "hybrid"):
            semantic, model = self.semantic(session, query, pool, candidates)

        keyword_rank = {hit.invoice_id: rank for rank, hit in enumerate(keyword, start=1)}
        semantic_rank = {invoice_id: rank for rank, (invoice_id, _) in enumerate(semantic, start=1)}
        snippets = {hit.invoice_id: hit.snippet for hit in keyword}
        if mode == "keyword":
            ranked = [(hit.invoice_id, hit.score) for hit in keyword]
        elif mode == "semantic":
            ranked = semantic
        else:
            ranked = reciprocal_rank_fusion([hit.invoice_id for hit in keyword], [invoice_id for invoice_id, _ in semantic])
        ranked = ranked[:limit]

        found = session.execute(select(Invoice, Document).join(Document, Invoice.document_id == Document.id).where(Invoice.id.in_([i for i, _ in ranked])))
        rows = {invoice.id: (invoice, document) for invoice, document in found}
        items = [
            SearchHit(
                invoice_id=invoice.id,
                document_id=document.id,
                filename=document.original_filename,
                document_status=document.status.value,
                invoice_number=invoice.invoice_number,
                invoice_date=invoice.invoice_date,
                supplier_name=invoice.supplier_name,
                customer_name=invoice.customer_name,
                total=invoice.total,
                currency=invoice.currency,
                needs_review=invoice.needs_review,
                score=round(score, 6),
                keyword_rank=keyword_rank.get(invoice_id),
                semantic_rank=semantic_rank.get(invoice_id),
                snippet=snippets.get(invoice_id),
            )
            for invoice_id, score in ranked
            if invoice_id in rows
            for invoice, document in [rows[invoice_id]]
        ]
        return SearchResponse(query=query, mode=mode, semantic_model=model, total=len(items), items=items)
