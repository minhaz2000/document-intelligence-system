"""Document endpoints: upload, list, detail, results, text, history, reprocess.

Requests only store files and queue jobs; OCR, LLM calls and embeddings run in the worker.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, File, Query, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.views import document_detail, document_out, get_document_or_404, invoice_counts, invoice_out, latest_jobs
from app.config import Settings
from app.deps import get_app_settings, get_queue, get_session, get_storage
from app.errors import AppError
from app.ingestion import IngestionError, detect_file_type
from app.models import Document, DocumentStatus, Invoice, Job, JobStatus, Page, ProcessingEvent, ValidationIssue
from app.queue import JobQueue
from app.schemas import (
    DocumentHistory,
    DocumentList,
    DocumentOut,
    DocumentResults,
    DocumentStatusName,
    DocumentText,
    ErrorBody,
    EventOut,
    IssueOut,
    PageOut,
    ReprocessResponse,
    UploadItem,
    UploadResponse,
)
from app.search.service import InvoiceFilters
from app.storage.files import EmptyFileError, FileStorage, FileTooLargeError

router = APIRouter(tags=["documents"])

ACTIVE_JOB_STATUSES = (JobStatus.QUEUED, JobStatus.RUNNING)


def _store_upload(session: Session, storage: FileStorage, queue: JobQueue, upload: UploadFile, max_bytes: int) -> UploadItem:
    """Store one file, check its type by magic bytes and queue it. Never raises for a bad file."""
    name = (upload.filename or "file")[:255]
    try:
        stored = storage.save(upload.file, name, max_bytes)
    except FileTooLargeError as exc:
        return UploadItem(filename=name, status="REJECTED", error=ErrorBody(code="FILE_TOO_LARGE", message=str(exc)))
    except EmptyFileError as exc:
        return UploadItem(filename=name, status="REJECTED", error=ErrorBody(code="EMPTY_FILE", message=str(exc)))

    document = Document(original_filename=name, stored_path=stored.key, size_bytes=stored.size_bytes, sha256=stored.sha256)
    session.add(document)
    session.flush()
    try:
        detected = detect_file_type(storage.path(stored.key), stored.filename)
    except IngestionError as exc:
        document.status = DocumentStatus.FAILED
        document.error_message = str(exc)
        session.add(ProcessingEvent(document_id=document.id, event_type="upload_rejected", message=str(exc), data={"code": exc.code}))
        return UploadItem(filename=name, status="FAILED", document_id=document.id, error=ErrorBody(code=exc.code, message=str(exc)))
    document.file_type, document.mime_type = detected.file_type, detected.mime_type
    session.add(ProcessingEvent(document_id=document.id, event_type="uploaded", message=f"Uploaded {detected.file_type.upper()} ({stored.size_bytes} bytes)", data={"sha256": stored.sha256}))
    job = queue.enqueue(session, document.id)
    return UploadItem(filename=name, status="QUEUED", document_id=document.id, job_id=job.id)


@router.post("/documents", status_code=202, response_model=UploadResponse)
def upload_documents(
    files: list[UploadFile] = File(..., description="One or more PDF, JPG/PNG, TIFF, XLSX, XLS or CSV files"),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
    queue: JobQueue = Depends(get_queue),
    storage: FileStorage = Depends(get_storage),
) -> UploadResponse:
    """Upload files and queue one processing job per accepted file (202). Files with an unsupported or
    mismatched type become FAILED documents; empty or oversized files are rejected and not stored."""
    items = [_store_upload(session, storage, queue, upload, settings.max_file_size_bytes) for upload in files]
    session.commit()
    for item in items:
        if item.job_id:
            queue.dispatch(item.job_id)
    if all(item.status == "REJECTED" for item in items):
        too_large = all(item.error and item.error.code == "FILE_TOO_LARGE" for item in items)
        raise AppError(413 if too_large else 400, "PAYLOAD_TOO_LARGE" if too_large else "NO_FILES_ACCEPTED", "No file was accepted", [item.model_dump() for item in items])
    return UploadResponse(
        items=items,
        queued=sum(item.status == "QUEUED" for item in items),
        failed=sum(item.status == "FAILED" for item in items),
        rejected=sum(item.status == "REJECTED" for item in items),
    )


@router.get("/documents", response_model=DocumentList)
def list_documents(
    status: DocumentStatusName | None = None,
    needs_review: bool | None = None,
    file_type: str | None = Query(default=None, description="pdf, jpeg, png, tiff, xlsx, xls or csv"),
    supplier: str | None = Query(default=None, description="Documents with an invoice from this supplier (partial, case-insensitive)"),
    date_from: date | None = Query(default=None, description="Invoice date on or after"),
    date_to: date | None = Query(default=None, description="Invoice date on or before"),
    amount_min: Decimal | None = Query(default=None, description="Invoice total at least"),
    amount_max: Decimal | None = Query(default=None, description="Invoice total at most"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_session),
) -> DocumentList:
    """List documents, newest first. Invoice filters match documents with at least one such invoice."""
    filters = InvoiceFilters(
        status=DocumentStatus(status) if status else None,
        file_type=file_type,
        supplier=supplier,
        date_from=date_from,
        date_to=date_to,
        amount_min=amount_min,
        amount_max=amount_max,
    )
    stmt = select(Document).where(*filters.document_conditions())
    if needs_review is not None:
        stmt = stmt.where(Document.needs_review.is_(needs_review))
    invoice_conditions = filters.invoice_conditions()
    if invoice_conditions:
        stmt = stmt.where(Document.id.in_(select(Invoice.document_id).where(*invoice_conditions)))
    total = session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    documents = list(session.scalars(stmt.order_by(Document.created_at.desc(), Document.id).offset((page - 1) * page_size).limit(page_size)))
    ids = [document.id for document in documents]
    counts, jobs = invoice_counts(session, ids), latest_jobs(session, ids)
    return DocumentList(items=[document_out(d, counts.get(d.id, 0), jobs.get(d.id)) for d in documents], total=total, page=page, page_size=page_size)


@router.get("/documents/{document_id}", response_model=DocumentOut)
def get_document(document_id: str, session: Session = Depends(get_session)) -> DocumentOut:
    """Document metadata, status, progress and latest job."""
    return document_detail(session, get_document_or_404(session, document_id))


@router.get("/documents/{document_id}/results", response_model=DocumentResults)
def get_results(document_id: str, session: Session = Depends(get_session)) -> DocumentResults:
    """Extracted invoices with line items, validation issues and corrections, plus document-level issues."""
    document = get_document_or_404(session, document_id)
    document_issues = session.scalars(select(ValidationIssue).where(ValidationIssue.document_id == document.id, ValidationIssue.invoice_id.is_(None)).order_by(ValidationIssue.id))
    return DocumentResults(
        document_id=document.id,
        status=document.status.value,
        needs_review=document.needs_review,
        invoices=[invoice_out(invoice) for invoice in document.invoices],
        document_issues=[IssueOut.model_validate(issue) for issue in document_issues],
    )


@router.get("/documents/{document_id}/text", response_model=DocumentText)
def get_text(
    document_id: str,
    offset: int = Query(default=0, ge=0, description="Pages to skip"),
    limit: int = Query(default=100, ge=1, le=500, description="Maximum pages to return"),
    session: Session = Depends(get_session),
) -> DocumentText:
    """Extracted text per page (method, OCR confidence), in windows of up to 500 pages."""
    document = get_document_or_404(session, document_id)
    total = session.scalar(select(func.count()).select_from(Page).where(Page.document_id == document.id)) or 0
    pages = session.scalars(select(Page).where(Page.document_id == document.id).order_by(Page.page_number).offset(offset).limit(limit))
    return DocumentText(document_id=document.id, page_count=document.page_count, total_pages=total, offset=offset, limit=limit, pages=[PageOut.model_validate(p) for p in pages])


@router.get("/documents/{document_id}/history", response_model=DocumentHistory)
def get_history(document_id: str, session: Session = Depends(get_session)) -> DocumentHistory:
    """Processing events (upload, jobs, pages, invoices, corrections, errors), oldest first."""
    document = get_document_or_404(session, document_id)
    return DocumentHistory(document_id=document.id, events=[EventOut.model_validate(event) for event in document.events])


def queue_reprocess(session: Session, queue: JobQueue, document: Document) -> Job:
    """Queue a new processing job for ``document`` (caller commits, then dispatches).
    Raises 409 when a job for it is already queued or running."""
    active = session.scalar(select(Job.id).where(Job.document_id == document.id, Job.status.in_(ACTIVE_JOB_STATUSES)).limit(1))
    if active is not None:
        raise AppError(409, "CONFLICT", f"Document {document.id} already has an active job ({active})")
    document.status = DocumentStatus.QUEUED
    document.progress = 0.0
    document.error_message = None
    return queue.enqueue(session, document.id, kind="reprocess_document")


@router.post("/documents/{document_id}/reprocess", status_code=202, response_model=ReprocessResponse)
def reprocess_document(document_id: str, session: Session = Depends(get_session), queue: JobQueue = Depends(get_queue)) -> ReprocessResponse:
    """Run the pipeline again. Manual corrections are kept and re-applied to the new results."""
    document = get_document_or_404(session, document_id)
    job = queue_reprocess(session, queue, document)
    session.commit()
    queue.dispatch(job.id)
    return ReprocessResponse(document_id=document.id, job_id=job.id, status=document.status.value)
