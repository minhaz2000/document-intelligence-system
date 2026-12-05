"""Duplicate detection against invoices and files already in the database.

Only *earlier* records count as originals (a document uploaded before this one, or an earlier segment
of the same document), so the second upload is the one flagged, and reprocessing the original never
flags it against its own later copy.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.orm import Session

from app.models import Document, Invoice
from app.schemas import IssueData


def _earlier_documents(document: Document) -> ColumnElement[bool]:
    return or_(
        Document.created_at < document.created_at,
        and_(Document.created_at == document.created_at, Document.id < document.id),
    )


def find_duplicate_file(session: Session, document: Document) -> Document | None:
    """The earliest other document with the same SHA-256, if any."""
    return session.scalars(
        select(Document)
        .where(Document.sha256 == document.sha256, Document.id != document.id, _earlier_documents(document))
        .order_by(Document.created_at, Document.id)
        .limit(1)
    ).first()


def duplicate_file_issue(original: Document) -> IssueData:
    """DUPLICATE_FILE issue pointing at the original upload."""
    return IssueData(
        code="DUPLICATE_FILE",
        severity="error",
        field=None,
        message=f"Identical file (same SHA-256) was already uploaded as '{original.original_filename}'",
        expected=None,
        actual=original.id,
    )


def find_duplicate_invoice(session: Session, invoice: Invoice) -> Invoice | None:
    """An earlier invoice with the same normalised supplier and invoice number, if any."""
    if not invoice.supplier_norm or not invoice.invoice_number:
        return None
    document = session.get(Document, invoice.document_id)
    assert document is not None
    same_doc_earlier = and_(Invoice.document_id == invoice.document_id, Invoice.segment_index < invoice.segment_index)
    other_doc_earlier = and_(Invoice.document_id != invoice.document_id, _earlier_documents(document))
    return session.scalars(
        select(Invoice)
        .join(Document, Invoice.document_id == Document.id)
        .where(
            Invoice.supplier_norm == invoice.supplier_norm,
            Invoice.invoice_number == invoice.invoice_number,
            Invoice.id != invoice.id,
            or_(same_doc_earlier, other_doc_earlier),
        )
        .order_by(Document.created_at, Invoice.segment_index)
        .limit(1)
    ).first()


def duplicate_invoice_issue(original: Invoice) -> IssueData:
    """DUPLICATE_INVOICE issue pointing at the original invoice."""
    return IssueData(
        code="DUPLICATE_INVOICE",
        severity="error",
        field="invoice_number",
        message=f"Invoice '{original.invoice_number}' from this supplier already exists (document {original.document_id})",
        expected=None,
        actual=original.id,
    )
