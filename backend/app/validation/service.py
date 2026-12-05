"""Database-facing validation: run the rules and duplicate checks for a stored invoice, persist the
issues and keep ``needs_review`` flags up to date.

Issues carry a ``stage``. ``extraction`` issues (ungrounded or unparseable values) cannot be
recomputed from the stored invoice, so re-validation keeps them, except for fields a person has
since corrected. ``validation`` and ``duplicates`` issues are recomputed every time.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Document, Invoice, Page, ValidationIssue
from app.schemas import IssueData
from app.validation.convert import invoice_to_extraction
from app.validation.duplicates import duplicate_file_issue, duplicate_invoice_issue, find_duplicate_file, find_duplicate_invoice
from app.validation.rules import ValidationConfig, needs_review, validate_invoice

RECOMPUTED_STAGES = ("validation", "duplicates")


def config_from_settings(settings: Settings) -> ValidationConfig:
    """Validation thresholds from application settings."""
    return ValidationConfig(
        tolerance=Decimal(str(settings.validation_tolerance)),
        low_confidence_threshold=settings.low_confidence_threshold,
        max_amount=Decimal(str(settings.validation_max_amount)),
    )


def to_issue_rows(document_id: str, invoice_id: str | None, issues: list[IssueData], stage: str) -> list[ValidationIssue]:
    """ORM rows for ``issues``."""
    return [ValidationIssue(document_id=document_id, invoice_id=invoice_id, stage=stage, **issue.model_dump()) for issue in issues]


def _as_data(row: ValidationIssue) -> IssueData:
    return IssueData(code=row.code, severity=row.severity, field=row.field, message=row.message, expected=row.expected, actual=row.actual)  # type: ignore[arg-type]


def segment_ocr_confidence(session: Session, invoice: Invoice) -> float | None:
    """Lowest OCR confidence among the OCR'd pages of the invoice's page range (None if none were OCR'd)."""
    if invoice.page_start is None or invoice.page_end is None:
        return None
    values = session.scalars(
        select(Page.ocr_confidence).where(
            Page.document_id == invoice.document_id,
            Page.page_number.between(invoice.page_start, invoice.page_end),
            Page.method == "ocr",
            Page.ocr_confidence.is_not(None),
        )
    ).all()
    return min(values) if values else None


def validate_stored_invoice(session: Session, invoice: Invoice, config: ValidationConfig, today: date) -> list[IssueData]:
    """(Re)validate ``invoice``: recompute rule and duplicate issues, drop extraction issues for manually
    corrected fields, update ``invoice.needs_review``. Returns all current issues of the invoice."""
    session.flush()
    session.execute(delete(ValidationIssue).where(ValidationIssue.invoice_id == invoice.id, ValidationIssue.stage.in_(RECOMPUTED_STAGES)))
    manual = [name for name, source in (invoice.field_source or {}).items() if source == "manual"]
    if manual:
        session.execute(delete(ValidationIssue).where(ValidationIssue.invoice_id == invoice.id, ValidationIssue.stage == "extraction", ValidationIssue.field.in_(manual)))
    kept = [_as_data(row) for row in session.scalars(select(ValidationIssue).where(ValidationIssue.invoice_id == invoice.id))]

    rule_issues = validate_invoice(invoice_to_extraction(invoice), config, today, segment_ocr_confidence(session, invoice))
    original = find_duplicate_invoice(session, invoice)
    duplicate_issues = [duplicate_invoice_issue(original)] if original is not None else []
    session.add_all(to_issue_rows(invoice.document_id, invoice.id, rule_issues, "validation"))
    session.add_all(to_issue_rows(invoice.document_id, invoice.id, duplicate_issues, "duplicates"))

    issues = kept + rule_issues + duplicate_issues
    invoice.needs_review = needs_review(issues)
    session.flush()
    return issues


def check_duplicate_file(session: Session, document: Document) -> IssueData | None:
    """Record a document-level DUPLICATE_FILE issue if an earlier upload has the same SHA-256."""
    session.execute(delete(ValidationIssue).where(ValidationIssue.document_id == document.id, ValidationIssue.invoice_id.is_(None), ValidationIssue.code == "DUPLICATE_FILE"))
    original = find_duplicate_file(session, document)
    if original is None:
        return None
    issue = duplicate_file_issue(original)
    session.add_all(to_issue_rows(document.id, None, [issue], "duplicates"))
    return issue


def refresh_document_review(session: Session, document: Document) -> bool:
    """Set ``document.needs_review`` from its invoices and its document-level error issues."""
    session.flush()
    invoice_flag = session.scalar(select(Invoice.id).where(Invoice.document_id == document.id, Invoice.needs_review.is_(True)).limit(1))
    document_error = session.scalar(
        select(ValidationIssue.id).where(ValidationIssue.document_id == document.id, ValidationIssue.invoice_id.is_(None), ValidationIssue.severity == "error").limit(1)
    )
    document.needs_review = invoice_flag is not None or document_error is not None
    return document.needs_review
