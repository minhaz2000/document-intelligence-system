"""Document processing pipeline run by the worker: detect -> ingest/OCR -> segment -> extract -> ground
-> validate -> store.

Pages are streamed: each page is saved and committed as soon as it is read (so progress and text are
visible through the API while a long PDF is processed), and each invoice segment is extracted and
validated as soon as the segmenter closes it, then indexed for keyword and semantic search.
Reprocessing first removes all previous results except manual corrections, which are re-applied to
the re-extracted invoice of the same segment.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.extraction.segmenter import segment_pages
from app.extraction.service import ExtractionOutcome, ExtractionService
from app.ingestion import IngestionOptions, detect_file_type, open_reader, options_from_settings
from app.ingestion.base import DocumentReader, PageResult
from app.ingestion.detect import SPREADSHEET_TYPES
from app.ingestion.spreadsheet import SpreadsheetReader
from app.models import Document, DocumentStatus, Embedding, Invoice, Page, ProcessingEvent, SearchText, ValidationIssue
from app.schemas import IssueData
from app.search import SearchIndexer, build_indexer
from app.storage.files import FileStorage, LocalFileStorage
from app.validation.convert import apply_extraction
from app.validation.corrections import reapply_corrections, unmatched_corrections
from app.validation.service import check_duplicate_file, config_from_settings, refresh_document_review, to_issue_rows, validate_stored_invoice

INGEST_PROGRESS_SHARE = 0.95  # page reading + extraction; the rest is the final bookkeeping

Heartbeat = Callable[[float | None], None]


class DocumentNotFoundError(LookupError):
    """The job's document row no longer exists (permanent: retrying cannot help)."""


@dataclass
class _Run:
    """State of one processing run."""

    session: Session
    document: Document
    job_id: str
    heartbeat: Heartbeat
    invoices: int = 0
    review: int = 0
    ocr_pages: int = 0
    methods: set[str] = field(default_factory=set)

    def event(self, event_type: str, message: str, data: dict[str, Any] | None = None) -> None:
        self.session.add(ProcessingEvent(document_id=self.document.id, job_id=self.job_id, event_type=event_type, message=message, data=data))


class DocumentProcessor:
    """Processes one document end to end. Raises ``IngestionError`` for unusable files (permanent) and
    any other exception for unexpected failures (the worker retries those)."""

    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        storage: FileStorage | None = None,
        extraction: ExtractionService | None = None,
        ingestion_options: IngestionOptions | None = None,
        indexer: SearchIndexer | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        self.session_factory = session_factory
        self.storage = storage or LocalFileStorage(settings.upload_dir)
        self.extraction = extraction or ExtractionService(settings)
        self.options = ingestion_options or options_from_settings(settings)
        self.validation = config_from_settings(settings)
        self.indexer = indexer or build_indexer(settings, session_factory.kw["bind"])
        self.today = today

    def process(self, document_id: str, job_id: str, heartbeat: Heartbeat) -> None:
        """Run the full pipeline for ``document_id`` and mark it COMPLETED."""
        with self.session_factory() as session:
            document = session.get(Document, document_id)
            if document is None:
                raise DocumentNotFoundError(f"Document {document_id} not found")
            run = _Run(session, document, job_id, heartbeat)
            self._reset(run)
            path = self.storage.path(document.stored_path)
            detected = detect_file_type(path, document.original_filename)
            document.file_type, document.mime_type = detected.file_type, detected.mime_type
            duplicate = check_duplicate_file(session, document)
            run.event("file_detected", f"Detected {detected.file_type.upper()}", {"file_type": detected.file_type, "duplicate_of": duplicate.actual if duplicate else None})
            session.commit()

            with open_reader(path, detected.file_type, self.options) as reader:
                document.page_count = reader.page_count
                session.commit()
                if detected.file_type in SPREADSHEET_TYPES:
                    assert isinstance(reader, SpreadsheetReader)
                    self._process_sheets(run, reader)
                else:
                    self._process_pages(run, reader)

            if run.invoices == 0:
                issue = IssueData(code="NO_INVOICE_FOUND", severity="error", field=None, message="No invoice could be identified in this document")
                session.add_all(to_issue_rows(document.id, None, [issue], "extraction"))
            orphaned = unmatched_corrections(session, document.id)
            if orphaned:
                run.event("corrections_not_reapplied", f"{orphaned} earlier correction(s) match no invoice segment of this run; kept for audit", {"count": orphaned})
            refresh_document_review(session, document)
            document.status = DocumentStatus.COMPLETED
            document.progress = 1.0
            run.event(
                "processing_completed",
                f"{run.invoices} invoice(s) from {document.page_count} page(s); {run.review} need review",
                {"invoices": run.invoices, "needs_review": run.review, "pages": document.page_count, "ocr_pages": run.ocr_pages, "methods": sorted(run.methods)},
            )
            session.commit()

    def _reset(self, run: _Run) -> None:
        """Remove results of any previous run (corrections are kept: deleting an invoice only unlinks
        them) and mark the document PROCESSING."""
        document, session = run.document, run.session
        for model in (Embedding, SearchText, ValidationIssue, Invoice, Page):
            session.execute(delete(model).where(model.document_id == document.id))
        session.expire(document, ["pages", "invoices"])
        document.status = DocumentStatus.PROCESSING
        document.error_message = None
        document.needs_review = False
        document.progress = 0.0
        run.event("processing_started", "Processing started")
        session.commit()

    def _save_page(self, run: _Run, page: PageResult, page_count: int) -> None:
        """Persist one page, log its warnings, commit and report progress."""
        run.session.add(Page(document_id=run.document.id, page_number=page.page_number, text=page.text, method=page.method, ocr_confidence=page.ocr_confidence, char_count=page.char_count))
        if page.method == "ocr":
            run.ocr_pages += 1
        for warning in page.warnings:
            run.event("page_warning", f"Page {page.page_number}: {warning}", {"page": page.page_number})
        progress = INGEST_PROGRESS_SHARE * page.page_number / max(1, page_count)
        run.document.progress = progress
        run.session.commit()
        run.heartbeat(progress)

    def _saved_pages(self, run: _Run, reader: DocumentReader) -> Iterator[PageResult]:
        """Stream the reader's pages, persisting each before passing it on."""
        for page in reader.pages():
            self._save_page(run, page, reader.page_count)
            yield page

    def _process_pages(self, run: _Run, reader: DocumentReader) -> None:
        """PDF / image: segment the page stream into invoices and extract each one."""
        for segment in segment_pages(self._saved_pages(run, reader)):
            outcome = self.extraction.extract_segment(segment)
            self._store_invoice(run, outcome, segment.index, segment.page_start, segment.page_end, f"pages {segment.page_start}-{segment.page_end}", segment.text)
            run.heartbeat(None)

    def _process_sheets(self, run: _Run, reader: SpreadsheetReader) -> None:
        """Spreadsheet: every sheet is a page; every detected record is an invoice (no LLM)."""
        for sheet in reader.sheets():
            page = sheet.page
            self._save_page(run, page, reader.page_count)
            if sheet.header_row is None:
                run.event("sheet_skipped", f"Sheet '{page.label}': no header row with invoice columns found", {"sheet": page.label})
            for record in sheet.records:
                self._store_invoice(run, self.extraction.extract_spreadsheet(record), run.invoices, page.page_number, page.page_number, record.source_ref, "")

    def _store_invoice(self, run: _Run, outcome: ExtractionOutcome, segment_index: int, page_start: int, page_end: int, source_ref: str, body: str) -> None:
        """Insert one invoice with its extraction issues, re-apply earlier manual corrections of this
        segment, validate, index ``body`` (the segment text) for search and commit."""
        session = run.session
        invoice = Invoice(document_id=run.document.id, segment_index=segment_index, page_start=page_start, page_end=page_end, source_ref=source_ref)
        apply_extraction(invoice, outcome.invoice)
        session.add(invoice)
        session.flush()
        session.add_all(to_issue_rows(run.document.id, invoice.id, outcome.issues, "extraction"))
        corrected = reapply_corrections(session, invoice)
        if corrected:
            run.event("corrections_reapplied", f"Re-applied manual value(s) for {', '.join(corrected)} ({source_ref})", {"invoice_id": invoice.id, "fields": corrected})
        issues = validate_stored_invoice(session, invoice, self.validation, self.today())
        for warning in self.indexer.index_invoice(session, invoice, body):
            run.event("embedding_failed", f"Embedding skipped for invoice {invoice.invoice_number or invoice.id}: {warning}", {"invoice_id": invoice.id})
        run.invoices += 1
        run.review += int(invoice.needs_review)
        if outcome.invoice.extraction_method:
            run.methods.add(outcome.invoice.extraction_method)
        run.event(
            "invoice_extracted",
            f"Invoice {invoice.invoice_number or '(no number)'} ({source_ref}): {'; '.join(outcome.notes)}",
            {"invoice_id": invoice.id, "method": outcome.invoice.extraction_method, "issues": sorted({issue.code for issue in issues}), "needs_review": invoice.needs_review},
        )
        session.commit()
