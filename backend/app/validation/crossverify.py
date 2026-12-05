"""Cross-verification of two documents (PDF<->PDF, PDF<->Excel, ...).

Invoices are matched by normalised invoice number (case and punctuation ignored); matched pairs are
compared field by field. Amounts are equal within the tolerance, text after normalisation. Line items
are compared by count and by the sum of their amounts, because two sources rarely word or order
lines identically.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.orm import Session

from app.extraction.normalize import normalize_text
from app.models import Document
from app.schemas import (
    INVOICE_SCALAR_FIELDS,
    MONEY_FIELDS,
    CrossVerifyResult,
    FieldDifference,
    InvoiceComparison,
    InvoiceExtraction,
    UnmatchedInvoice,
)
from app.validation.convert import invoice_to_extraction


@dataclass(frozen=True)
class IdentifiedInvoice:
    """An extraction plus the id of the stored invoice it came from."""

    invoice_id: str | None
    data: InvoiceExtraction


def match_key(invoice_number: str | None) -> str | None:
    """Invoice number reduced to upper-case letters and digits; None when nothing is left."""
    if not invoice_number:
        return None
    return re.sub(r"[^A-Z0-9]", "", invoice_number.upper()) or None


def _text(value: object) -> str | None:
    if value is None:
        return None
    return format(value, "f") if isinstance(value, Decimal) else str(value)


def _equal(field: str, a: object, b: object, tolerance: Decimal) -> bool:
    if a is None or b is None:
        return a is b
    if field == "invoice_number":
        return match_key(str(a)) == match_key(str(b))
    if field in MONEY_FIELDS or field == "line_items.sum_amount":
        return abs(Decimal(a) - Decimal(b)) <= tolerance  # type: ignore[arg-type]
    if isinstance(a, str) and isinstance(b, str):
        return normalize_text(a) == normalize_text(b)
    return a == b


def _line_summary(invoice: InvoiceExtraction) -> dict[str, object]:
    amounts = [item.amount for item in invoice.line_items]
    total = sum(amounts, Decimal(0)) if amounts and all(a is not None for a in amounts) else None  # type: ignore[arg-type]
    return {"line_items.count": len(invoice.line_items), "line_items.sum_amount": total}


def compare_invoices(a: InvoiceExtraction, b: InvoiceExtraction, tolerance: Decimal) -> list[FieldDifference]:
    """Field-level differences between two invoices (null vs value counts as a difference)."""
    values_a = {name: getattr(a, name) for name in INVOICE_SCALAR_FIELDS} | _line_summary(a)
    values_b = {name: getattr(b, name) for name in INVOICE_SCALAR_FIELDS} | _line_summary(b)
    return [
        FieldDifference(field=name, value_a=_text(values_a[name]), value_b=_text(values_b[name]))
        for name in values_a
        if not _equal(name, values_a[name], values_b[name], tolerance)
    ]


def _unmatched(item: IdentifiedInvoice) -> UnmatchedInvoice:
    return UnmatchedInvoice(invoice_id=item.invoice_id, invoice_number=item.data.invoice_number, total=item.data.total)


def cross_verify(document_a: str, invoices_a: list[IdentifiedInvoice], document_b: str, invoices_b: list[IdentifiedInvoice], tolerance: Decimal) -> CrossVerifyResult:
    """Match invoices of A and B by invoice number and report differences and unmatched invoices.
    Repeated numbers are paired in document order; invoices without a number cannot be matched."""
    pending_b: dict[str, list[IdentifiedInvoice]] = defaultdict(list)
    result = CrossVerifyResult(document_a=document_a, document_b=document_b)
    for item in invoices_b:
        key = match_key(item.data.invoice_number)
        if key is None:
            result.only_in_b.append(_unmatched(item))
        else:
            pending_b[key].append(item)
    for item in invoices_a:
        key = match_key(item.data.invoice_number)
        if key is None or not pending_b.get(key):
            result.only_in_a.append(_unmatched(item))
            continue
        other = pending_b[key].pop(0)
        differences = compare_invoices(item.data, other.data, tolerance)
        result.matched.append(
            InvoiceComparison(
                invoice_number=item.data.invoice_number or key,
                invoice_a_id=item.invoice_id,
                invoice_b_id=other.invoice_id,
                differences=differences,
                consistent=not differences,
            )
        )
    result.only_in_b += [_unmatched(item) for items in pending_b.values() for item in items]
    result.consistent = not result.only_in_a and not result.only_in_b and all(match.consistent for match in result.matched)
    return result


def cross_verify_documents(session: Session, document_a_id: str, document_b_id: str, tolerance: Decimal) -> CrossVerifyResult:
    """Load both documents' stored invoices and cross-verify them. Raises ``LookupError`` for an unknown id."""
    loaded = []
    for document_id in (document_a_id, document_b_id):
        document = session.get(Document, document_id)
        if document is None:
            raise LookupError(f"Document {document_id} not found")
        loaded.append([IdentifiedInvoice(invoice.id, invoice_to_extraction(invoice)) for invoice in document.invoices])
    return cross_verify(document_a_id, loaded[0], document_b_id, loaded[1], tolerance)
