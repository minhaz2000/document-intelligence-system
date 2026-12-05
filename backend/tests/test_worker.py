"""Worker + pipeline end to end on the DB queue: real files, rule-based extraction (no network)."""

from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.ingestion import IngestionOptions
from app.models import Correction, Document, DocumentStatus, Invoice, Job, JobStatus, ProcessingEvent, ValidationIssue, utcnow
from app.pipeline import DocumentProcessor
from app.queue import DBQueue
from app.storage.files import LocalFileStorage
from app.validation.corrections import correct_invoice
from app.validation.service import config_from_settings, refresh_document_review, validate_stored_invoice
from app.worker import Worker
from tests.factories import INVOICE_LINES, make_text_pdf, make_xlsx

TODAY = date(2026, 12, 5)


@pytest.fixture
def storage(settings: Settings) -> LocalFileStorage:
    return LocalFileStorage(settings.upload_dir)


@pytest.fixture
def queue(session_factory: sessionmaker[Session]) -> DBQueue:
    return DBQueue(session_factory, max_attempts=3, retry_base_seconds=0, stale_seconds=60)


def _processor(settings: Settings, factory: sessionmaker[Session], storage: LocalFileStorage) -> DocumentProcessor:
    return DocumentProcessor(settings, factory, storage=storage, ingestion_options=IngestionOptions(ocr=None), today=lambda: TODAY)


@pytest.fixture
def worker(settings: Settings, session_factory: sessionmaker[Session], storage: LocalFileStorage, queue: DBQueue) -> Worker:
    return Worker(queue, _processor(settings, session_factory, storage), session_factory, worker_id="test-worker")


def _upload(factory: sessionmaker[Session], storage: LocalFileStorage, queue: DBQueue, name: str, content: bytes) -> tuple[str, str]:
    stored = storage.save(io.BytesIO(content), name, max_bytes=10_000_000)
    with factory() as session:
        doc = Document(original_filename=name, stored_path=stored.key, size_bytes=stored.size_bytes, sha256=stored.sha256)
        session.add(doc)
        session.flush()
        job = queue.enqueue(session, doc.id)
        session.commit()
        return doc.id, job.id


def _pdf_bytes(tmp_path: Path, lines: list[str] = INVOICE_LINES, name: str = "inv.pdf") -> bytes:
    return make_text_pdf(tmp_path / name, [lines]).read_bytes()


def _doc(factory: sessionmaker[Session], doc_id: str) -> Document:
    with factory() as session:
        doc = session.get(Document, doc_id)
        assert doc is not None
        _ = doc.invoices, doc.pages, doc.events
        for invoice in doc.invoices:
            _ = invoice.line_items, invoice.issues
        return doc


def _issue_codes(factory: sessionmaker[Session], doc_id: str) -> set[str]:
    with factory() as session:
        return set(session.scalars(select(ValidationIssue.code).where(ValidationIssue.document_id == doc_id)))


def test_digital_pdf_processed_end_to_end(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    doc_id, job_id = _upload(session_factory, storage, queue, "inv.pdf", _pdf_bytes(tmp_path))
    assert worker.run_until_idle() == 1

    doc = _doc(session_factory, doc_id)
    assert doc.status == DocumentStatus.COMPLETED and doc.progress == 1.0 and doc.error_message is None
    assert doc.file_type == "pdf" and doc.page_count == 1
    assert [p.method for p in doc.pages] == ["text"]
    [invoice] = doc.invoices
    assert invoice.invoice_number == "INV-2024-0042"
    assert invoice.total == Decimal("247.50") and invoice.supplier_norm == "acme trading"
    assert invoice.extraction_method == "rules" and invoice.page_start == 1
    events = [e.event_type for e in doc.events]
    for expected in ("job_queued", "job_started", "processing_started", "file_detected", "invoice_extracted", "processing_completed", "job_succeeded"):
        assert expected in events
    with session_factory() as session:
        job = session.get(Job, job_id)
        assert job is not None and job.status == JobStatus.SUCCEEDED and job.progress == 1.0


def test_multi_invoice_pdf_becomes_several_invoices(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    second = [line.replace("INV-2024-0042", "INV-2024-0043") for line in INVOICE_LINES]
    content = make_text_pdf(tmp_path / "multi.pdf", [INVOICE_LINES, second], with_table=False).read_bytes()
    doc_id, _ = _upload(session_factory, storage, queue, "multi.pdf", content)
    worker.run_until_idle()
    doc = _doc(session_factory, doc_id)
    assert [(i.invoice_number, i.page_start, i.page_end) for i in doc.invoices] == [("INV-2024-0042", 1, 1), ("INV-2024-0043", 2, 2)]


def test_planted_total_error_needs_review(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    lines = [line.replace("Total: 247.50", "Total: 300.00") for line in INVOICE_LINES]
    doc_id, _ = _upload(session_factory, storage, queue, "bad.pdf", _pdf_bytes(tmp_path, lines))
    worker.run_until_idle()
    doc = _doc(session_factory, doc_id)
    assert doc.status == DocumentStatus.COMPLETED
    assert doc.needs_review and doc.invoices[0].needs_review
    issue = next(i for i in doc.invoices[0].issues if i.code == "TOTAL_MISMATCH")
    assert (issue.expected, issue.actual, issue.stage) == ("247.50", "300.00", "validation")


def test_spreadsheet_rows_become_invoices(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    rows = [
        ["Invoice No", "Date", "Supplier", "Subtotal", "Tax", "Total", "Currency"],
        ["S-1", "2026-01-10", "Beta Supplies", 100, 10, 110, "EUR"],
        ["S-2", "2026-01-11", "Beta Supplies", 200, 20, 999, "EUR"],
    ]
    content = make_xlsx(tmp_path / "book.xlsx", {"Jan": rows, "Notes": [["just a note"]]}).read_bytes()
    doc_id, _ = _upload(session_factory, storage, queue, "book.xlsx", content)
    worker.run_until_idle()
    doc = _doc(session_factory, doc_id)
    assert doc.status == DocumentStatus.COMPLETED and doc.page_count == 2
    assert [(i.invoice_number, i.source_ref, i.extraction_method) for i in doc.invoices] == [("S-1", "Jan!row 2", "spreadsheet"), ("S-2", "Jan!row 3", "spreadsheet")]
    assert [i.needs_review for i in doc.invoices] == [False, True]
    assert "sheet_skipped" in [e.event_type for e in doc.events]


def test_corrupted_file_fails_permanently_without_retry(session_factory, storage, queue, worker) -> None:
    doc_id, job_id = _upload(session_factory, storage, queue, "broken.pdf", b"%PDF-1.4\n garbage without objects")
    assert worker.run_until_idle() == 1
    doc = _doc(session_factory, doc_id)
    assert doc.status == DocumentStatus.FAILED and doc.error_message
    with session_factory() as session:
        job = session.get(Job, job_id)
        assert job is not None and job.status == JobStatus.FAILED and job.attempts == 1
    event = next(e for e in doc.events if e.event_type == "ingestion_error")
    assert event.data == {"code": "CORRUPTED_FILE"}


def test_type_mismatch_fails_with_readable_message(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    doc_id, _ = _upload(session_factory, storage, queue, "invoice.png", _pdf_bytes(tmp_path))
    worker.run_until_idle()
    doc = _doc(session_factory, doc_id)
    assert doc.status == DocumentStatus.FAILED
    assert "extension '.png'" in (doc.error_message or "")


def test_spreadsheet_without_invoices_needs_review(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    doc_id, _ = _upload(session_factory, storage, queue, "notes.csv", b"hello,world\nfoo,bar\n")
    worker.run_until_idle()
    doc = _doc(session_factory, doc_id)
    assert doc.status == DocumentStatus.COMPLETED and doc.needs_review
    assert _issue_codes(session_factory, doc_id) == {"NO_INVOICE_FOUND"}


def test_duplicate_file_and_invoice_flag_only_the_later_upload(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    content = _pdf_bytes(tmp_path)
    first, _ = _upload(session_factory, storage, queue, "a.pdf", content)
    worker.run_until_idle()
    second, _ = _upload(session_factory, storage, queue, "b.pdf", content)
    worker.run_until_idle()

    assert not {"DUPLICATE_FILE", "DUPLICATE_INVOICE"} & _issue_codes(session_factory, first)
    assert {"DUPLICATE_FILE", "DUPLICATE_INVOICE"} <= _issue_codes(session_factory, second)
    doc = _doc(session_factory, second)
    assert doc.needs_review
    original = _doc(session_factory, first)
    dup = next(i for i in doc.invoices[0].issues if i.code == "DUPLICATE_INVOICE")
    assert dup.actual == original.invoices[0].id

    # reprocessing the original must not flag it against its later copy
    with session_factory() as session:
        queue.enqueue(session, first)
        session.commit()
    worker.run_until_idle()
    assert not {"DUPLICATE_FILE", "DUPLICATE_INVOICE"} & _issue_codes(session_factory, first)


def test_duplicate_invoice_with_different_file(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    _upload(session_factory, storage, queue, "a.pdf", _pdf_bytes(tmp_path))
    # same supplier (legal suffix differs) and number, different bytes
    lines = [line.replace("Acme Trading Ltd", "ACME Trading Limited") for line in INVOICE_LINES]
    second, _ = _upload(session_factory, storage, queue, "b.pdf", _pdf_bytes(tmp_path, lines, "b.pdf"))
    worker.run_until_idle()
    codes = _issue_codes(session_factory, second)
    assert "DUPLICATE_INVOICE" in codes and "DUPLICATE_FILE" not in codes


def test_reprocess_replaces_previous_results(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    doc_id, _ = _upload(session_factory, storage, queue, "inv.pdf", _pdf_bytes(tmp_path))
    worker.run_until_idle()
    with session_factory() as session:
        queue.enqueue(session, doc_id)
        session.commit()
    worker.run_until_idle()
    doc = _doc(session_factory, doc_id)
    assert len(doc.invoices) == 1 and len(doc.pages) == 1
    assert [e.event_type for e in doc.events].count("processing_completed") == 2


class _FlakyProcessor:
    """Fails the first ``failures`` calls with a transient error, then delegates."""

    def __init__(self, inner: DocumentProcessor, failures: int) -> None:
        self.inner, self.failures, self.calls = inner, failures, 0

    def process(self, document_id: str, job_id: str, heartbeat) -> None:  # noqa: ANN001
        self.calls += 1
        if self.calls <= self.failures:
            heartbeat(0.1)
            raise ConnectionError("database briefly unavailable")
        self.inner.process(document_id, job_id, heartbeat)


def test_transient_failure_is_retried_then_succeeds(tmp_path: Path, settings, session_factory, storage, queue) -> None:
    flaky = _FlakyProcessor(_processor(settings, session_factory, storage), failures=1)
    worker = Worker(queue, flaky, session_factory, worker_id="w")  # type: ignore[arg-type]
    doc_id, job_id = _upload(session_factory, storage, queue, "inv.pdf", _pdf_bytes(tmp_path))
    worker.run_until_idle()
    assert flaky.calls == 2
    assert _doc(session_factory, doc_id).status == DocumentStatus.COMPLETED
    with session_factory() as session:
        job = session.get(Job, job_id)
        assert job is not None and job.status == JobStatus.SUCCEEDED and job.attempts == 2
        events = list(session.scalars(select(ProcessingEvent.event_type).where(ProcessingEvent.job_id == job_id)))
    assert "processing_error" in events and "job_retry_scheduled" in events


def test_persistent_failure_exhausts_attempts(tmp_path: Path, settings, session_factory, storage, queue) -> None:
    flaky = _FlakyProcessor(_processor(settings, session_factory, storage), failures=99)
    worker = Worker(queue, flaky, session_factory, worker_id="w")  # type: ignore[arg-type]
    doc_id, job_id = _upload(session_factory, storage, queue, "inv.pdf", _pdf_bytes(tmp_path))
    worker.run_until_idle()
    assert flaky.calls == 3
    doc = _doc(session_factory, doc_id)
    assert doc.status == DocumentStatus.FAILED
    assert "ConnectionError" in (doc.error_message or "")
    with session_factory() as session:
        job = session.get(Job, job_id)
        assert job is not None and job.status == JobStatus.FAILED and job.attempts == 3


def test_progress_reported_per_page(tmp_path: Path, settings, session_factory, storage, queue) -> None:
    seen: list[float | None] = []
    processor = _processor(settings, session_factory, storage)
    content = make_text_pdf(tmp_path / "three.pdf", [INVOICE_LINES] * 3, with_table=False).read_bytes()
    doc_id, job_id = _upload(session_factory, storage, queue, "three.pdf", content)
    processor.process(doc_id, job_id, seen.append)
    page_progress = [p for p in seen if p is not None]
    assert len(page_progress) == 3 and page_progress == sorted(page_progress) and page_progress[-1] < 1.0


def test_worker_recovers_stale_job(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    doc_id, job_id = _upload(session_factory, storage, queue, "inv.pdf", _pdf_bytes(tmp_path))
    assert queue.claim(job_id, "dead-worker") is not None
    with session_factory() as session:
        session.execute(update(Job).where(Job.id == job_id).values(heartbeat_at=utcnow() - timedelta(hours=1)))
        session.commit()
    worker.run_until_idle()
    assert _doc(session_factory, doc_id).status == DocumentStatus.COMPLETED


def _reprocess(factory: sessionmaker[Session], queue: DBQueue, worker: Worker, doc_id: str) -> None:
    with factory() as session:
        queue.enqueue(session, doc_id)
        session.commit()
    worker.run_until_idle()


def test_revalidation_after_manual_correction(tmp_path: Path, settings, session_factory, storage, queue, worker) -> None:
    lines = [line.replace("Total: 247.50", "Total: 300.00") for line in INVOICE_LINES]
    doc_id, _ = _upload(session_factory, storage, queue, "bad.pdf", _pdf_bytes(tmp_path, lines))
    worker.run_until_idle()
    with session_factory() as session:
        invoice = session.scalars(select(Invoice).where(Invoice.document_id == doc_id)).one()
        correct_invoice(session, invoice, {"total": Decimal("247.50")})
        issues = validate_stored_invoice(session, invoice, config_from_settings(settings), TODAY)
        assert "TOTAL_MISMATCH" not in {i.code for i in issues}
        document = session.get(Document, doc_id)
        assert document is not None
        refresh_document_review(session, document)
        session.commit()
    doc = _doc(session_factory, doc_id)
    assert not doc.invoices[0].needs_review and not doc.needs_review
    assert doc.invoices[0].field_source["total"] == "manual" and doc.invoices[0].field_confidence["total"] == 1.0


def test_reprocess_keeps_and_reapplies_manual_corrections(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    lines = [line.replace("Total: 247.50", "Total: 300.00") for line in INVOICE_LINES]
    doc_id, _ = _upload(session_factory, storage, queue, "bad.pdf", _pdf_bytes(tmp_path, lines))
    worker.run_until_idle()
    with session_factory() as session:
        invoice = session.scalars(select(Invoice).where(Invoice.document_id == doc_id)).one()
        correct_invoice(session, invoice, {"total": Decimal("250.00"), "customer_name": "Globex Corp"})
        correct_invoice(session, invoice, {"total": Decimal("247.50")})  # the latest value per field wins
        session.commit()
        old_invoice_id = invoice.id

    _reprocess(session_factory, queue, worker, doc_id)

    doc = _doc(session_factory, doc_id)
    [invoice] = doc.invoices
    assert invoice.id != old_invoice_id  # results were rebuilt
    assert invoice.total == Decimal("247.50") and invoice.customer_name == "Globex Corp"
    assert invoice.field_source["total"] == "manual" and invoice.field_source["customer_name"] == "manual"
    assert invoice.field_source["invoice_number"] == "rules"  # untouched fields come from extraction
    assert not invoice.needs_review and not doc.needs_review  # validation ran on the corrected values
    with session_factory() as session:
        rows = list(session.scalars(select(Correction).where(Correction.document_id == doc_id).order_by(Correction.id)))
    # every correction row is kept as audit trail and re-linked to the new invoice
    assert [(r.field, r.old_value, r.new_value) for r in rows] == [
        ("total", "300.00", "250.00"),
        ("customer_name", "Globex Corporation", "Globex Corp"),
        ("total", "250.00", "247.50"),
    ]
    assert {r.invoice_id for r in rows} == {invoice.id}
    event = next(e for e in doc.events if e.event_type == "corrections_reapplied")
    assert event.data == {"invoice_id": invoice.id, "fields": ["customer_name", "total"]}

    # a second reprocess re-applies them again
    _reprocess(session_factory, queue, worker, doc_id)
    assert _doc(session_factory, doc_id).invoices[0].total == Decimal("247.50")


def test_correction_for_vanished_segment_is_kept_and_reported(tmp_path: Path, session_factory, storage, queue, worker) -> None:
    doc_id, _ = _upload(session_factory, storage, queue, "inv.pdf", _pdf_bytes(tmp_path))
    worker.run_until_idle()
    with session_factory() as session:
        invoice = session.scalars(select(Invoice).where(Invoice.document_id == doc_id)).one()
        correct_invoice(session, invoice, {"tax": Decimal("22.50")})
        invoice.source_ref = "pages 9-9"  # simulate a segment that the next run no longer produces
        session.execute(update(Correction).where(Correction.document_id == doc_id).values(source_ref="pages 9-9"))
        session.commit()

    _reprocess(session_factory, queue, worker, doc_id)

    doc = _doc(session_factory, doc_id)
    assert doc.invoices[0].field_source["tax"] == "rules"
    with session_factory() as session:
        [row] = session.scalars(select(Correction).where(Correction.document_id == doc_id)).all()
        assert row.invoice_id is None
    event = next(e for e in doc.events if e.event_type == "corrections_not_reapplied")
    assert event.data == {"count": 1}
