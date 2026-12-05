"""Manual corrections: record old/new values, apply them, and re-apply them after reprocessing.

Every correction is kept as an audit row. Reprocessing replaces the invoice rows, so a correction is
located again by its document, ``segment_index`` and ``source_ref`` (e.g. ``pages 3-4`` or
``Sheet1!row 7``); the latest value per field is applied to the re-extracted invoice with
``field_source = "manual"``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.extraction.normalize import normalize_supplier
from app.models import Correction, Invoice, LineItem
from app.schemas import INVOICE_SCALAR_FIELDS, MONEY_FIELDS, LineItemData

CORRECTABLE_FIELDS = (*INVOICE_SCALAR_FIELDS, "line_items")
MANUAL_CONFIDENCE = 1.0


def _scalar_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _line_items_json(items: list[LineItemData]) -> str:
    return json.dumps([{name: _scalar_text(value) for name, value in item.model_dump().items()} for item in items])


def serialize_value(field: str, value: Any) -> str | None:
    """Text form stored in ``corrections.old_value`` / ``new_value`` (line items as a JSON list)."""
    if field == "line_items":
        return _line_items_json(list(value or []))
    return _scalar_text(value)


def deserialize_value(field: str, text: str | None) -> Any:
    """Inverse of ``serialize_value``."""
    if field == "line_items":
        return [LineItemData.model_validate(item) for item in json.loads(text or "[]")]
    if text is None:
        return None
    if field == "invoice_date":
        return date.fromisoformat(text)
    if field in MONEY_FIELDS:
        return Decimal(text)
    return text


def current_value(invoice: Invoice, field: str) -> Any:
    """The invoice's present value of ``field`` (line items as ``LineItemData``)."""
    if field == "line_items":
        return [LineItemData(description=i.description, quantity=i.quantity, unit_price=i.unit_price, amount=i.amount) for i in invoice.line_items]
    return getattr(invoice, field)


def apply_value(invoice: Invoice, field: str, value: Any) -> None:
    """Set ``field`` to a manual value: source ``manual``, confidence 1.0, supplier key kept in sync."""
    if field not in CORRECTABLE_FIELDS:
        raise ValueError(f"Field '{field}' cannot be corrected")
    if field == "line_items":
        invoice.line_items = [
            LineItem(position=position, description=item.description, quantity=item.quantity, unit_price=item.unit_price, amount=item.amount)
            for position, item in enumerate(value or [])
        ]
    else:
        setattr(invoice, field, value)
        if field == "supplier_name":
            invoice.supplier_norm = normalize_supplier(value)
    # reassign the JSON dicts so SQLAlchemy detects the change
    invoice.field_source = {**(invoice.field_source or {}), field: "manual"}
    invoice.field_confidence = {**(invoice.field_confidence or {}), field: MANUAL_CONFIDENCE}


def correct_invoice(session: Session, invoice: Invoice, changes: Mapping[str, Any]) -> list[Correction]:
    """Apply ``changes`` (field -> typed value) to ``invoice`` and record one correction row per field.
    A value equal to the current one is still recorded: it confirms the field as reviewed."""
    rows = []
    for field, value in changes.items():
        row = Correction(
            document_id=invoice.document_id,
            invoice_id=invoice.id,
            segment_index=invoice.segment_index,
            source_ref=invoice.source_ref,
            field=field,
            old_value=serialize_value(field, current_value(invoice, field)),
            new_value=serialize_value(field, value),
        )
        apply_value(invoice, field, value)
        session.add(row)
        rows.append(row)
    session.flush()
    return rows


def reapply_corrections(session: Session, invoice: Invoice) -> list[str]:
    """Re-apply the latest correction per field recorded for the invoice's segment, and re-link those
    rows to the new invoice. Returns the corrected field names."""
    location = Correction.source_ref.is_(None) if invoice.source_ref is None else Correction.source_ref == invoice.source_ref
    rows = session.scalars(
        select(Correction)
        .where(Correction.document_id == invoice.document_id, Correction.segment_index == invoice.segment_index, location)
        .order_by(Correction.id)
    ).all()
    latest: dict[str, Correction] = {}
    for row in rows:
        row.invoice_id = invoice.id
        latest[row.field] = row
    for field, row in latest.items():
        apply_value(invoice, field, deserialize_value(field, row.new_value))
    session.flush()
    return sorted(latest)


def unmatched_corrections(session: Session, document_id: str) -> int:
    """Number of the document's corrections no longer linked to any invoice (their segment is gone)."""
    return len(session.scalars(select(Correction.id).where(Correction.document_id == document_id, Correction.invoice_id.is_(None))).all())
