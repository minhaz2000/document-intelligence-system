"""Builds the searchable text and the embeddings of an invoice (run by the worker)."""

from __future__ import annotations

import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Invoice, SearchText
from app.search.embeddings import Embedder, EmbeddingError
from app.search.vector_store import VectorStore

EMBED_MAX_CHARS = 6000  # fields + the start of the page text; keeps each request well under model limits


def invoice_fields_text(invoice: Invoice) -> str:
    """Key invoice values and line descriptions as one line of text."""
    values = [
        invoice.invoice_number,
        invoice.supplier_name,
        invoice.customer_name,
        invoice.currency,
        invoice.invoice_date.isoformat() if invoice.invoice_date else None,
        format(invoice.total, "f") if invoice.total is not None else None,
        *(item.description for item in invoice.line_items),
    ]
    return " | ".join(str(value) for value in values if value)


def upsert_search_text(session: Session, invoice: Invoice, body: str | None = None) -> SearchText:
    """Create or refresh the invoice's ``search_texts`` row. ``body`` None keeps the stored page text
    (used after a manual correction: cheap, so it runs in the request; vectors are rebuilt on reprocess)."""
    row = session.scalar(select(SearchText).where(SearchText.invoice_id == invoice.id))
    if row is None:
        row = SearchText(invoice_id=invoice.id, document_id=invoice.document_id, body=body or "")
        session.add(row)
    elif body is not None:
        row.body = body
    row.fields = invoice_fields_text(invoice)
    session.flush()
    return row


class SearchIndexer:
    """Writes ``search_texts`` rows (keyword index) and one vector per embedder (semantic index)."""

    def __init__(self, embedders: list[Embedder], vector_store: VectorStore) -> None:
        self.embedders = embedders
        self.vector_store = vector_store

    def index_invoice(self, session: Session, invoice: Invoice, body: str) -> list[str]:
        """Index ``invoice`` with its source text ``body``. Returns warnings for embedders that failed
        (the invoice stays searchable by keyword and by the remaining embedders)."""
        row = upsert_search_text(session, invoice, body)
        content = f"{row.fields}\n{row.body}"[:EMBED_MAX_CHARS]
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        warnings = []
        for embedder in self.embedders:
            try:
                vector = embedder.embed([content], "document")[0]
            except EmbeddingError as exc:
                warnings.append(f"{embedder.model}: {exc}")
                continue
            self.vector_store.add(session, document_id=invoice.document_id, invoice_id=invoice.id, segment_index=invoice.segment_index, model=embedder.model, vector=vector, content_hash=content_hash)
        return warnings
