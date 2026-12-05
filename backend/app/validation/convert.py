"""Conversion between the ``Invoice`` ORM row and the ``InvoiceExtraction`` schema."""

from __future__ import annotations

from app.extraction.normalize import normalize_supplier
from app.models import Invoice, LineItem
from app.schemas import INVOICE_SCALAR_FIELDS, InvoiceExtraction, LineItemData


def invoice_to_extraction(invoice: Invoice) -> InvoiceExtraction:
    """Read a stored invoice (with its line items) back into the extraction schema."""
    return InvoiceExtraction(
        **{name: getattr(invoice, name) for name in INVOICE_SCALAR_FIELDS},
        line_items=[
            LineItemData(description=item.description, quantity=item.quantity, unit_price=item.unit_price, amount=item.amount)
            for item in invoice.line_items
        ],
        field_confidence=dict(invoice.field_confidence or {}),
        field_source=dict(invoice.field_source or {}),
        extraction_method=invoice.extraction_method,
    )


def apply_extraction(invoice: Invoice, data: InvoiceExtraction) -> None:
    """Copy extracted values onto ``invoice``, replacing its line items and recomputing ``supplier_norm``."""
    for name in INVOICE_SCALAR_FIELDS:
        setattr(invoice, name, getattr(data, name))
    invoice.supplier_norm = normalize_supplier(data.supplier_name)
    invoice.field_confidence = dict(data.field_confidence)
    invoice.field_source = dict(data.field_source)
    invoice.extraction_method = data.extraction_method
    invoice.line_items = [
        LineItem(position=position, description=item.description, quantity=item.quantity, unit_price=item.unit_price, amount=item.amount)
        for position, item in enumerate(data.line_items)
    ]
