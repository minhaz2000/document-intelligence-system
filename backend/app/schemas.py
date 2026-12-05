"""Pydantic request/response schemas."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ErrorBody(BaseModel):
    """Machine-readable error detail."""

    code: str
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    """Envelope used by every non-2xx response."""

    error: ErrorBody


class HealthResponse(BaseModel):
    """Service health and configuration summary (never exposes secrets)."""

    status: Literal["ok", "degraded"]
    version: str
    database: Literal["ok", "error"]
    queue_backend: str
    llm_configured: bool
    tesseract_available: bool


# --- extraction -----------------------------------------------------------------------------------

ExtractionMethod = Literal["llm", "rules", "spreadsheet"]
FieldSource = Literal["llm", "rules", "spreadsheet", "manual"]

INVOICE_SCALAR_FIELDS = ("invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency")
LINE_ITEM_FIELDS = ("description", "quantity", "unit_price", "amount")
MONEY_FIELDS = ("subtotal", "tax", "total")


class LineItemData(BaseModel):
    """One extracted line item. Missing values stay null."""

    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None

    def is_empty(self) -> bool:
        """True when no field has a value."""
        return all(getattr(self, name) is None for name in LINE_ITEM_FIELDS)


class InvoiceExtraction(BaseModel):
    """Normalised extraction output for one invoice (dates ISO, money as Decimal, ISO 4217 currency)."""

    invoice_number: str | None = None
    invoice_date: date | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    currency: str | None = None
    line_items: list[LineItemData] = Field(default_factory=list)
    field_confidence: dict[str, float] = Field(default_factory=dict)
    field_source: dict[str, FieldSource] = Field(default_factory=dict)
    extraction_method: ExtractionMethod | None = None


class IssueData(BaseModel):
    """A validation finding: ``{code, severity, field, message, expected, actual}``."""

    code: str
    severity: Literal["error", "warning"]
    field: str | None = None
    message: str
    expected: str | None = None
    actual: str | None = None


# --- cross-verification ---------------------------------------------------------------------------


class FieldDifference(BaseModel):
    """One field whose value differs between two matched invoices."""

    field: str
    value_a: str | None
    value_b: str | None


class InvoiceComparison(BaseModel):
    """Two invoices matched by invoice number, and their differences (empty list = consistent)."""

    invoice_number: str
    invoice_a_id: str | None = None
    invoice_b_id: str | None = None
    differences: list[FieldDifference] = Field(default_factory=list)
    consistent: bool = True


class UnmatchedInvoice(BaseModel):
    """An invoice found in only one of the two documents."""

    invoice_id: str | None = None
    invoice_number: str | None
    total: Decimal | None = None


class CrossVerifyResult(BaseModel):
    """Result of comparing the invoices of document A with those of document B."""

    document_a: str
    document_b: str
    matched: list[InvoiceComparison] = Field(default_factory=list)
    only_in_a: list[UnmatchedInvoice] = Field(default_factory=list)
    only_in_b: list[UnmatchedInvoice] = Field(default_factory=list)
    consistent: bool = True


# --- API: documents, jobs, results ------------------------------------------------------------------

DocumentStatusName = Literal["QUEUED", "PROCESSING", "COMPLETED", "FAILED"]
JobStatusName = Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED"]


class JobOut(BaseModel):
    """A background job and its progress."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    document_id: str
    kind: str
    status: JobStatusName
    attempts: int
    max_attempts: int
    progress: float
    worker_id: str | None
    last_error: str | None
    available_at: datetime
    heartbeat_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class DocumentOut(BaseModel):
    """Document metadata, status and progress."""

    id: str
    filename: str
    file_type: str | None
    mime_type: str | None
    size_bytes: int
    sha256: str
    status: DocumentStatusName
    error_message: str | None
    needs_review: bool
    page_count: int | None
    progress: float
    invoice_count: int
    created_at: datetime
    updated_at: datetime
    latest_job: JobOut | None = None


class DocumentList(BaseModel):
    """One page of documents."""

    items: list[DocumentOut]
    total: int
    page: int
    page_size: int


class UploadItem(BaseModel):
    """Outcome for one uploaded file. ``status`` REJECTED means nothing was stored (empty or too large);
    FAILED means the document was stored but its type check failed, so no job was queued."""

    filename: str
    status: Literal["QUEUED", "FAILED", "REJECTED"]
    document_id: str | None = None
    job_id: str | None = None
    error: ErrorBody | None = None


class UploadResponse(BaseModel):
    """Per-file upload results."""

    items: list[UploadItem]
    queued: int
    failed: int
    rejected: int


class ReprocessResponse(BaseModel):
    """A newly queued processing job."""

    document_id: str
    job_id: str
    status: DocumentStatusName


class ReprocessFailedResponse(BaseModel):
    """Jobs queued for every FAILED document."""

    items: list[ReprocessResponse]
    count: int


class LineItemOut(LineItemData):
    """A stored line item."""

    position: int


class IssueOut(BaseModel):
    """A stored validation issue."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    invoice_id: str | None
    code: str
    severity: Literal["error", "warning"]
    stage: str
    field: str | None
    message: str
    expected: str | None
    actual: str | None


class CorrectionOut(BaseModel):
    """One manual correction (audit row)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    invoice_id: str | None
    field: str
    old_value: str | None
    new_value: str | None
    created_at: datetime


class InvoiceOut(BaseModel):
    """An extracted invoice with line items, issues and correction history."""

    id: str
    document_id: str
    segment_index: int
    page_start: int | None
    page_end: int | None
    source_ref: str | None
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    currency: str | None
    line_items: list[LineItemOut]
    field_confidence: dict[str, float]
    field_source: dict[str, str]
    extraction_method: str | None
    needs_review: bool
    issues: list[IssueOut]
    corrections: list[CorrectionOut]
    updated_at: datetime


class DocumentResults(BaseModel):
    """All extraction and validation results of a document."""

    document_id: str
    status: DocumentStatusName
    needs_review: bool
    invoices: list[InvoiceOut]
    document_issues: list[IssueOut]


class PageOut(BaseModel):
    """Extracted text of one page / frame / sheet."""

    model_config = ConfigDict(from_attributes=True)

    page_number: int
    method: str
    ocr_confidence: float | None
    char_count: int
    text: str


class DocumentText(BaseModel):
    """A window of a document's pages."""

    document_id: str
    page_count: int | None
    total_pages: int
    offset: int
    limit: int
    pages: list[PageOut]


class EventOut(BaseModel):
    """One processing event."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    job_id: str | None
    event_type: str
    message: str
    data: dict[str, Any] | None
    created_at: datetime


class DocumentHistory(BaseModel):
    """Processing events of a document, oldest first."""

    document_id: str
    events: list[EventOut]


class InvoiceCorrectionRequest(BaseModel):
    """Fields to correct. Only fields present in the body change; ``null`` clears a value.
    Values must already be normalised: ISO dates, plain decimal amounts, ISO 4217 currency."""

    model_config = ConfigDict(extra="forbid")

    invoice_number: str | None = Field(default=None, max_length=100)
    invoice_date: date | None = None
    supplier_name: str | None = Field(default=None, max_length=255)
    customer_name: str | None = Field(default=None, max_length=255)
    subtotal: Decimal | None = Field(default=None, max_digits=18, decimal_places=2)
    tax: Decimal | None = Field(default=None, max_digits=18, decimal_places=2)
    total: Decimal | None = Field(default=None, max_digits=18, decimal_places=2)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    line_items: list[LineItemData] | None = None


# --- API: search and cross-verification ------------------------------------------------------------

SearchMode = Literal["keyword", "semantic", "hybrid"]


class SearchHit(BaseModel):
    """One matching invoice. ``score`` is BM25/ts_rank (keyword), cosine (semantic) or RRF (hybrid)."""

    invoice_id: str
    document_id: str
    filename: str
    document_status: DocumentStatusName
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    total: Decimal | None
    currency: str | None
    needs_review: bool
    score: float
    keyword_rank: int | None = None
    semantic_rank: int | None = None
    snippet: str | None = None


class SearchResponse(BaseModel):
    """Search results. ``semantic_model`` names the embedding model used (null for keyword mode)."""

    query: str
    mode: SearchMode
    semantic_model: str | None
    total: int
    items: list[SearchHit]


class CrossVerifyRequest(BaseModel):
    """Two documents to compare."""

    document_a: str
    document_b: str
