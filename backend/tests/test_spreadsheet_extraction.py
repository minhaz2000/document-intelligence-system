"""Spreadsheet records skip the LLM and are normalised directly."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from app.config import Settings
from app.extraction import ExtractionService
from app.ingestion.spreadsheet import SpreadsheetReader, SpreadsheetRecord
from tests.factories import make_xlsx


class ExplodingClient:
    """Fails the test if the LLM is ever called."""

    model = "never"

    def generate_json(self, *args: object) -> str:
        raise AssertionError("spreadsheet rows must not reach the LLM")


def test_line_item_layout_workbook(tmp_path: Path) -> None:
    path = make_xlsx(
        tmp_path / "items.xlsx",
        {
            "Items": [
                ["Inv No", "Date", "Vendor", "Client", "Item", "Qty", "Rate", "Line Total", "Currency"],
                ["B-1", "2026-11-02", "Acme Ltd", "Globex", "Bolts", 10, 1.5, 15, "bdt"],
                ["", "", "", "", "Nuts", 4, "2.25", 9, ""],
                ["B-2", "03/11/2026", "Acme Ltd", "Initech", "Washers", 2, 1, 2, "BDT"],
            ]
        },
    )
    service = ExtractionService(Settings(_env_file=None), llm_client=ExplodingClient())  # type: ignore[arg-type]
    with SpreadsheetReader(path, "xlsx") as reader:
        records = [record for sheet in reader.sheets() for record in sheet.records]
    outcomes = [service.extract_spreadsheet(record) for record in records]
    first = outcomes[0].invoice
    assert first.extraction_method == "spreadsheet" and first.field_source["invoice_number"] == "spreadsheet"
    assert first.invoice_date == date(2026, 11, 2) and first.currency == "BDT"
    assert [(i.description, i.quantity, i.unit_price, i.amount) for i in first.line_items] == [
        ("Bolts", Decimal("10"), Decimal("1.5"), Decimal("15")),
        ("Nuts", Decimal("4"), Decimal("2.25"), Decimal("9")),
    ]
    assert outcomes[1].invoice.invoice_date == date(2026, 11, 3)
    assert all(not outcome.issues for outcome in outcomes)


def test_unparseable_cells_become_null_with_error_issue() -> None:
    record = SpreadsheetRecord(
        sheet="S", row_start=2, row_end=2, layout="invoice_rows",
        fields={"invoice_number": "X-1", "invoice_date": "not a date", "total": "twelve", "subtotal": "1,000.00"},
    )
    outcome = ExtractionService(Settings(_env_file=None)).extract_spreadsheet(record)
    invoice = outcome.invoice
    assert invoice.invoice_date is None and invoice.total is None and invoice.subtotal == Decimal("1000.00")
    assert {(i.code, i.field, i.severity) for i in outcome.issues} == {("INVALID_DATE", "invoice_date", "error"), ("INVALID_NUMBER", "total", "error")}
    assert invoice.field_confidence == {"invoice_number": 1.0, "subtotal": 1.0}
