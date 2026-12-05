"""Schema creation, required indexes, relationships, Decimal round-trip and cascades."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import inspect
from sqlalchemy.orm import Session, sessionmaker

from app.models import Correction, Document, DocumentStatus, Embedding, Invoice, LineItem, Page, ValidationIssue

EXPECTED_TABLES = {
    "documents", "pages", "jobs", "processing_events", "invoices",
    "line_items", "validation_issues", "corrections", "embeddings", "search_texts",
}


def _doc(**overrides: object) -> Document:
    values = {"original_filename": "a.pdf", "stored_path": "x/a.pdf", "size_bytes": 10, "sha256": "0" * 64}
    values.update(overrides)
    return Document(**values)


def test_all_tables_and_indexes_exist(session_factory: sessionmaker[Session]) -> None:
    inspector = inspect(session_factory.kw["bind"])
    assert EXPECTED_TABLES <= set(inspector.get_table_names())

    def indexed_columns(table: str) -> list[list[str]]:
        return [ix["column_names"] for ix in inspector.get_indexes(table)]

    assert ["status"] in indexed_columns("documents")
    assert ["sha256"] in indexed_columns("documents")
    assert ["supplier_norm", "invoice_number"] in indexed_columns("invoices")
    assert ["invoice_date"] in indexed_columns("invoices")
    assert ["total"] in indexed_columns("invoices")


def test_invoice_graph_roundtrip_keeps_decimals(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        doc = _doc()
        invoice = Invoice(
            invoice_number="INV-001", invoice_date=date(2026, 1, 31), supplier_name="Acme Ltd",
            supplier_norm="acme", subtotal=Decimal("100.10"), tax=Decimal("15.02"), total=Decimal("115.12"),
            currency="BDT", field_confidence={"total": 0.9}, field_source={"total": "rules"}, extraction_method="rules",
        )
        invoice.line_items.append(LineItem(position=1, description="Widget", quantity=Decimal("3"), unit_price=Decimal("33.3667"), amount=Decimal("100.10")))
        doc.invoices.append(invoice)
        doc.pages.append(Page(page_number=1, text="hello", method="text", char_count=5))
        session.add(doc)
        session.flush()
        invoice.issues.append(ValidationIssue(document_id=doc.id, code="TOTAL_MISMATCH", severity="error", message="m"))
        session.commit()
        doc_id = doc.id

    with session_factory() as session:
        loaded = session.get(Document, doc_id)
        assert loaded is not None and loaded.status is DocumentStatus.QUEUED
        inv = loaded.invoices[0]
        assert inv.total == Decimal("115.12") and isinstance(inv.total, Decimal)
        assert inv.line_items[0].unit_price == Decimal("33.3667")
        assert inv.invoice_date == date(2026, 1, 31)
        assert inv.field_source == {"total": "rules"}
        assert loaded.pages[0].text == "hello"


def test_deleting_document_cascades(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        doc = _doc()
        invoice = Invoice(invoice_number="1")
        doc.invoices.append(invoice)
        session.add(doc)
        session.flush()
        session.add(Correction(document_id=doc.id, invoice_id=invoice.id, segment_index=0, field="total", old_value="1", new_value="2"))
        session.add(Embedding(document_id=doc.id, invoice_id=invoice.id, model="hash", dim=2, vector=b"\x00" * 8, content_hash="h"))
        session.commit()
        session.delete(doc)
        session.commit()
        assert session.query(Invoice).count() == 0
        assert session.query(Correction).count() == 0
        assert session.query(Embedding).count() == 0


def test_deleting_invoice_keeps_its_corrections(session_factory: sessionmaker[Session]) -> None:
    """Reprocessing deletes invoice rows with a bulk DELETE: corrections must survive, unlinked."""
    from sqlalchemy import delete

    with session_factory() as session:
        doc = _doc()
        invoice = Invoice(invoice_number="1")
        doc.invoices.append(invoice)
        session.add(doc)
        session.flush()
        session.add(Correction(document_id=doc.id, invoice_id=invoice.id, segment_index=0, field="total", old_value="1", new_value="2"))
        session.commit()
        session.execute(delete(Invoice).where(Invoice.document_id == doc.id))
        session.commit()
        session.expire_all()
        [row] = session.query(Correction).all()
        assert row.invoice_id is None and row.document_id == doc.id and row.new_value == "2"
