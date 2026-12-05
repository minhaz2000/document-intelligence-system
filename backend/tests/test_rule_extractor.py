"""Rule-based extractor (regex + keyword proximity)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from app.extraction.rule_extractor import extract_rules, find_invoice_number
from app.extraction.segmenter import Segment, segment_pages
from app.ingestion import IngestionOptions, open_reader
from app.ingestion.base import PageResult
from tests.factories import make_text_pdf

BDT_INVOICE = """Dhaka Office Supplies Ltd.
House 12, Road 5, Dhanmondi, Dhaka
TAX INVOICE
Invoice No: INV-2026-0042
Invoice Date: 15/11/2026
Due Date: 30/11/2026
Bill To: Rahman Traders
Description Qty Unit Price Amount
A4 Paper Ream 10 450.00 4,500.00
Stapler Heavy Duty 2 1,250.00 2,500.00
Subtotal 7,000.00
VAT (15%) 1,050.00
Grand Total BDT 8,050.00
"""


def _segment(text: str, tables: list[list[list[str]]] | None = None, method: str = "text", conf: float | None = None) -> Segment:
    page = PageResult(page_number=1, text=text, method=method, ocr_confidence=conf, tables=tables or [])
    return Segment(index=0, pages=[page])


def test_full_invoice_text() -> None:
    result = extract_rules(_segment(BDT_INVOICE))
    assert result.invoice_number == "INV-2026-0042"
    assert result.invoice_date == date(2026, 11, 15)  # invoice date, not the due date
    assert result.supplier_name == "Dhaka Office Supplies Ltd."
    assert result.customer_name == "Rahman Traders"
    assert (result.subtotal, result.tax, result.total) == (Decimal("7000.00"), Decimal("1050.00"), Decimal("8050.00"))
    assert result.currency == "BDT"
    assert [(i.description, i.quantity, i.unit_price, i.amount) for i in result.line_items] == [
        ("A4 Paper Ream", Decimal("10"), Decimal("450.00"), Decimal("4500.00")),
        ("Stapler Heavy Duty", Decimal("2"), Decimal("1250.00"), Decimal("2500.00")),
    ]
    assert result.extraction_method == "rules"
    assert set(result.field_source.values()) == {"rules"}
    assert result.field_confidence["supplier_name"] < result.field_confidence["invoice_number"]  # positional guess


def test_labels_with_value_on_next_line_and_two_columns() -> None:
    text = "Supplier: Acme Trading Ltd    Invoice #: A/77-B\nBill To:\nGlobex Corporation\nDate: 5 Dec 2026\nAmount Due\n$1,099.00"
    result = extract_rules(_segment(text))
    assert result.supplier_name == "Acme Trading Ltd"
    assert result.invoice_number == "A/77-B"
    assert result.customer_name == "Globex Corporation"
    assert result.invoice_date == date(2026, 12, 5)
    assert result.total == Decimal("1099.00")
    assert result.currency == "USD"


def test_multi_word_label_in_second_column_is_cut() -> None:
    text = "TAX INVOICE\nSupplier: Acme Trading Ltd Invoice #: TI-501\nCustomer: Globex Corporation Invoice Date: 05 Dec 2026\nTotal: 10.00"
    result = extract_rules(_segment(text))
    assert result.customer_name == "Globex Corporation"
    assert result.supplier_name == "Acme Trading Ltd"


def test_supplier_fallback_skips_customer_and_item_lines() -> None:
    no_supplier = "INVOICE\nInvoice No: INV-9\nBill To: Riverside Care Home\nDescription Qty Unit Price Amount\nOffice chair 2 50.00 100.00\nTotal: 100.00"
    result = extract_rules(_segment(no_supplier))
    assert result.supplier_name is None
    assert result.customer_name == "Riverside Care Home"


def test_missing_values_stay_null() -> None:
    result = extract_rules(_segment("Some letter without invoice data\nRegards"))
    assert result.invoice_number is None and result.total is None and result.invoice_date is None
    assert result.line_items == []
    assert "invoice_number" not in result.field_confidence


def test_total_ignores_subtotal_and_table_header() -> None:
    text = "INVOICE\nInvoice No: X-1\nItem Qty Price Total\nWidget 1 5.00 5.00\nSub Total: 5.00\nTotal Tax: 0.50\nTotal: 5.50"
    result = extract_rules(_segment(text))
    assert (result.subtotal, result.total) == (Decimal("5.00"), Decimal("5.50"))


def test_find_invoice_number_rejects_words_and_dates() -> None:
    assert find_invoice_number("Invoice Date: 2026-12-05") is None
    assert find_invoice_number("Bill To: Globex") is None
    assert find_invoice_number("Inv # 2026/0001") == "2026/0001"


def test_line_items_from_pdf_table(tmp_path: Path) -> None:
    pdf = make_text_pdf(tmp_path / "table.pdf", pages=[["INVOICE", "Invoice No: T-1", "Total: 225.00"]])
    with open_reader(pdf, "pdf", IngestionOptions()) as reader:
        segment = next(segment_pages(reader.pages()))
    result = extract_rules(segment)
    assert [(i.description, i.amount) for i in result.line_items] == [("Steel bolts", Decimal("125.00")), ("Copper wire", Decimal("100.00"))]


def test_ocr_confidence_scales_field_confidence() -> None:
    clean = extract_rules(_segment(BDT_INVOICE))
    scanned = extract_rules(_segment(BDT_INVOICE, method="ocr", conf=0.5))
    assert scanned.field_confidence["total"] == clean.field_confidence["total"] * 0.5
