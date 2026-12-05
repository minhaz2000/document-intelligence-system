"""Business-rule validation of one extracted invoice.

Pure functions over ``InvoiceExtraction``: no database access (duplicates live in ``duplicates.py``).
Every finding is an ``IssueData`` ``{code, severity, field, message, expected, actual}``.
Arithmetic checks only run when every value they need is present: a missing value is reported once
as MISSING_FIELD (or not at all for optional fields), never as a mismatch.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from app.schemas import INVOICE_SCALAR_FIELDS, InvoiceExtraction, IssueData

REQUIRED_FIELDS = ("invoice_number", "invoice_date", "supplier_name", "total")
NON_NEGATIVE_FIELDS = ("subtotal", "tax", "total")  # line amounts may be negative (discount lines)
FUTURE_DATE_GRACE = timedelta(days=1)  # time-zone slack: "today" in Dhaka can be "tomorrow" in UTC
CENT = Decimal("0.01")


@dataclass(frozen=True)
class ValidationConfig:
    """Thresholds, normally built from settings."""

    tolerance: Decimal = Decimal("0.01")
    low_confidence_threshold: float = 0.6
    max_amount: Decimal = Decimal("1e12")


def _fmt(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _issue(code: str, severity: str, field: str | None, message: str, expected: object = None, actual: object = None) -> IssueData:
    return IssueData(code=code, severity=severity, field=field, message=message, expected=_fmt(expected), actual=_fmt(actual))  # type: ignore[arg-type]


def check_required(invoice: InvoiceExtraction) -> list[IssueData]:
    """MISSING_FIELD (error) for every required field without a value."""
    return [
        _issue("MISSING_FIELD", "error", name, f"Required field '{name}' is missing")
        for name in REQUIRED_FIELDS
        if getattr(invoice, name) in (None, "")
    ]


def _number_issues(field: str, value: Decimal | None, config: ValidationConfig, allow_negative: bool) -> list[IssueData]:
    if value is None:
        return []
    if not value.is_finite():
        return [_issue("INVALID_NUMBER", "error", field, f"'{field}' is not a finite number", actual=value)]
    if value < 0 and not allow_negative:
        return [_issue("INVALID_NUMBER", "error", field, f"'{field}' must not be negative", expected=">= 0", actual=value)]
    if abs(value) > config.max_amount:
        return [_issue("INVALID_NUMBER", "error", field, f"'{field}' has an implausible magnitude", expected=f"<= {config.max_amount:f}", actual=value)]
    return []


def check_numbers(invoice: InvoiceExtraction, config: ValidationConfig) -> list[IssueData]:
    """INVALID_NUMBER for non-finite, negative (where not allowed) or absurdly large amounts."""
    issues: list[IssueData] = []
    for name in NON_NEGATIVE_FIELDS:
        issues += _number_issues(name, getattr(invoice, name), config, allow_negative=False)
    for position, item in enumerate(invoice.line_items):
        prefix = f"line_items[{position}]"
        issues += _number_issues(f"{prefix}.quantity", item.quantity, config, allow_negative=False)
        issues += _number_issues(f"{prefix}.unit_price", item.unit_price, config, allow_negative=True)
        issues += _number_issues(f"{prefix}.amount", item.amount, config, allow_negative=True)
    return issues


def check_date(invoice: InvoiceExtraction, today: date) -> list[IssueData]:
    """INVALID_DATE when the invoice date lies in the future. (Unparseable dates are reported during
    extraction, because the parsed value is already null by the time it reaches validation.)"""
    if invoice.invoice_date is None or invoice.invoice_date <= today + FUTURE_DATE_GRACE:
        return []
    return [_issue("INVALID_DATE", "error", "invoice_date", "Invoice date is in the future", expected=f"<= {today.isoformat()}", actual=invoice.invoice_date.isoformat())]


def _differs(a: Decimal, b: Decimal, tolerance: Decimal) -> bool:
    return abs(a - b) > tolerance


def check_line_items(invoice: InvoiceExtraction, config: ValidationConfig) -> list[IssueData]:
    """LINE_ITEM_MISMATCH where quantity x unit_price, rounded to cents, differs from amount."""
    issues = []
    for position, item in enumerate(invoice.line_items):
        if item.quantity is None or item.unit_price is None or item.amount is None:
            continue
        expected = (item.quantity * item.unit_price).quantize(CENT, rounding=ROUND_HALF_UP)
        if _differs(expected, item.amount, config.tolerance):
            issues.append(_issue("LINE_ITEM_MISMATCH", "error", f"line_items[{position}].amount", f"Line {position + 1}: quantity x unit price does not equal the amount", expected=expected, actual=item.amount))
    return issues


def check_subtotal(invoice: InvoiceExtraction, config: ValidationConfig) -> list[IssueData]:
    """SUBTOTAL_MISMATCH when the line amounts do not add up to the subtotal (all amounts must be known)."""
    amounts = [item.amount for item in invoice.line_items]
    if invoice.subtotal is None or not amounts or any(amount is None for amount in amounts):
        return []
    expected = sum(amounts, Decimal(0))  # type: ignore[arg-type]
    if not _differs(expected, invoice.subtotal, config.tolerance):
        return []
    return [_issue("SUBTOTAL_MISMATCH", "error", "subtotal", "Sum of line amounts does not equal the subtotal", expected=expected, actual=invoice.subtotal)]


def check_total(invoice: InvoiceExtraction, config: ValidationConfig) -> list[IssueData]:
    """TOTAL_MISMATCH when subtotal + tax differs from total (all three must be known)."""
    if invoice.subtotal is None or invoice.tax is None or invoice.total is None:
        return []
    expected = invoice.subtotal + invoice.tax
    if not _differs(expected, invoice.total, config.tolerance):
        return []
    return [_issue("TOTAL_MISMATCH", "error", "total", "Subtotal plus tax does not equal the total", expected=expected, actual=invoice.total)]


def check_confidence(invoice: InvoiceExtraction, config: ValidationConfig, ocr_confidence: float | None) -> list[IssueData]:
    """LOW_CONFIDENCE (warning) for the source OCR and for each present field under the threshold.
    Fields set manually are trusted."""
    threshold = config.low_confidence_threshold
    issues = []
    if ocr_confidence is not None and ocr_confidence < threshold:
        issues.append(_issue("LOW_CONFIDENCE", "warning", None, "OCR confidence of the source pages is low", expected=f">= {threshold}", actual=round(ocr_confidence, 4)))
    for name in (*INVOICE_SCALAR_FIELDS, "line_items"):
        present = bool(invoice.line_items) if name == "line_items" else getattr(invoice, name) is not None
        if not present or invoice.field_source.get(name) == "manual":
            continue
        confidence = invoice.field_confidence.get(name)
        if confidence is not None and confidence < threshold:
            issues.append(_issue("LOW_CONFIDENCE", "warning", name, f"Low extraction confidence for '{name}'", expected=f">= {threshold}", actual=round(confidence, 4)))
    return issues


def validate_invoice(invoice: InvoiceExtraction, config: ValidationConfig, today: date, ocr_confidence: float | None = None) -> list[IssueData]:
    """Run every single-invoice rule and return the issues found."""
    return [
        *check_required(invoice),
        *check_numbers(invoice, config),
        *check_date(invoice, today),
        *check_line_items(invoice, config),
        *check_subtotal(invoice, config),
        *check_total(invoice, config),
        *check_confidence(invoice, config, ocr_confidence),
    ]


def needs_review(issues: list[IssueData]) -> bool:
    """True if any issue is an error or any required field has low confidence."""
    return any(issue.severity == "error" or (issue.code == "LOW_CONFIDENCE" and issue.field in REQUIRED_FIELDS) for issue in issues)
