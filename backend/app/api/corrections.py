"""Invoice endpoints: read one invoice and correct it manually."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.documents import ACTIVE_JOB_STATUSES
from app.api.views import get_invoice_or_404, invoice_out
from app.config import Settings
from app.deps import get_app_settings, get_session
from app.errors import AppError
from app.models import Job, ProcessingEvent
from app.schemas import InvoiceCorrectionRequest, InvoiceOut
from app.search.indexer import upsert_search_text
from app.validation.corrections import correct_invoice
from app.validation.service import config_from_settings, refresh_document_review, validate_stored_invoice

router = APIRouter(tags=["invoices"])


@router.get("/invoices/{invoice_id}", response_model=InvoiceOut)
def get_invoice(invoice_id: str, session: Session = Depends(get_session)) -> InvoiceOut:
    """One invoice with line items, validation issues and correction history."""
    return invoice_out(get_invoice_or_404(session, invoice_id))


@router.patch("/invoices/{invoice_id}", response_model=InvoiceOut)
def correct(invoice_id: str, body: InvoiceCorrectionRequest, session: Session = Depends(get_session), settings: Settings = Depends(get_app_settings)) -> InvoiceOut:
    """Manually correct fields: old and new values are stored in ``corrections``, the fields become
    ``field_source = manual`` (confidence 1.0) and the invoice is re-validated. Corrections survive
    reprocessing. Sending ``line_items`` replaces all line items."""
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    if not changes:
        raise AppError(422, "VALIDATION_ERROR", "No fields to correct")
    if "line_items" in changes and changes["line_items"] is None:
        changes["line_items"] = []
    invoice = get_invoice_or_404(session, invoice_id)
    active = session.scalar(select(Job.id).where(Job.document_id == invoice.document_id, Job.status.in_(ACTIVE_JOB_STATUSES)).limit(1))
    if active is not None:
        raise AppError(409, "CONFLICT", "The document is being processed; try again when its job has finished")

    rows = correct_invoice(session, invoice, changes)
    issues = validate_stored_invoice(session, invoice, config_from_settings(settings), date.today())
    refresh_document_review(session, invoice.document)
    upsert_search_text(session, invoice)
    fields = sorted(changes)
    session.add(
        ProcessingEvent(
            document_id=invoice.document_id,
            event_type="invoice_corrected",
            message=f"Manual correction of {', '.join(fields)} on invoice {invoice.invoice_number or invoice.id}",
            data={"invoice_id": invoice.id, "fields": fields, "correction_ids": [row.id for row in rows], "issues": sorted({i.code for i in issues})},
        )
    )
    session.commit()
    session.refresh(invoice)
    return invoice_out(invoice)
