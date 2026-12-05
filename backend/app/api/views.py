"""ORM -> response-schema conversion and lookups shared by the routers."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Document, Invoice, Job
from app.schemas import CorrectionOut, DocumentOut, InvoiceOut, IssueOut, JobOut, LineItemOut


def get_document_or_404(session: Session, document_id: str) -> Document:
    """Load a document or raise a 404 error."""
    document = session.get(Document, document_id)
    if document is None:
        raise AppError(404, "NOT_FOUND", f"Document {document_id} not found")
    return document


def get_invoice_or_404(session: Session, invoice_id: str) -> Invoice:
    """Load an invoice or raise a 404 error."""
    invoice = session.get(Invoice, invoice_id)
    if invoice is None:
        raise AppError(404, "NOT_FOUND", f"Invoice {invoice_id} not found")
    return invoice


def latest_jobs(session: Session, document_ids: list[str]) -> dict[str, Job]:
    """Most recently created job of each document."""
    latest: dict[str, Job] = {}
    for job in session.scalars(select(Job).where(Job.document_id.in_(document_ids)).order_by(Job.created_at, Job.id)):
        latest[job.document_id] = job
    return latest


def invoice_counts(session: Session, document_ids: list[str]) -> dict[str, int]:
    """Number of invoices per document."""
    rows = session.execute(select(Invoice.document_id, func.count()).where(Invoice.document_id.in_(document_ids)).group_by(Invoice.document_id))
    return {document_id: count for document_id, count in rows}


def document_out(document: Document, invoice_count: int, job: Job | None) -> DocumentOut:
    """Response model for a document."""
    return DocumentOut(
        id=document.id,
        filename=document.original_filename,
        file_type=document.file_type,
        mime_type=document.mime_type,
        size_bytes=document.size_bytes,
        sha256=document.sha256,
        status=document.status.value,
        error_message=document.error_message,
        needs_review=document.needs_review,
        page_count=document.page_count,
        progress=document.progress,
        invoice_count=invoice_count,
        created_at=document.created_at,
        updated_at=document.updated_at,
        latest_job=JobOut.model_validate(job) if job is not None else None,
    )


def document_detail(session: Session, document: Document) -> DocumentOut:
    """Response model for one document, with its invoice count and latest job."""
    return document_out(document, invoice_counts(session, [document.id]).get(document.id, 0), latest_jobs(session, [document.id]).get(document.id))


def invoice_out(invoice: Invoice) -> InvoiceOut:
    """Response model for an invoice with line items, issues (errors first) and corrections."""
    issues = sorted(invoice.issues, key=lambda issue: (issue.severity != "error", issue.id))
    return InvoiceOut(
        id=invoice.id,
        document_id=invoice.document_id,
        segment_index=invoice.segment_index,
        page_start=invoice.page_start,
        page_end=invoice.page_end,
        source_ref=invoice.source_ref,
        invoice_number=invoice.invoice_number,
        invoice_date=invoice.invoice_date,
        supplier_name=invoice.supplier_name,
        customer_name=invoice.customer_name,
        subtotal=invoice.subtotal,
        tax=invoice.tax,
        total=invoice.total,
        currency=invoice.currency,
        line_items=[
            LineItemOut(position=item.position, description=item.description, quantity=item.quantity, unit_price=item.unit_price, amount=item.amount)
            for item in invoice.line_items
        ],
        field_confidence=dict(invoice.field_confidence or {}),
        field_source=dict(invoice.field_source or {}),
        extraction_method=invoice.extraction_method,
        needs_review=invoice.needs_review,
        issues=[IssueOut.model_validate(issue) for issue in issues],
        corrections=[CorrectionOut.model_validate(row) for row in invoice.corrections],
        updated_at=invoice.updated_at,
    )
