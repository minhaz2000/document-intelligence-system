"""Pydantic request/response schemas."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field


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
