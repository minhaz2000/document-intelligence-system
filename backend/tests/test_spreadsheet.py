"""Spreadsheet ingestion: XLSX multi-sheet, XLS, CSV encodings/delimiters, header detection, both layouts."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
import xlrd

from app.ingestion import IngestionOptions, open_reader
from app.ingestion.errors import CorruptedFileError, EmptyDocumentError, EncryptedFileError
from app.ingestion.spreadsheet import (
    SpreadsheetReader,
    _excel_error,
    cell_to_str,
    decode_text,
    map_header,
    sniff_delimiter,
)
from tests.factories import make_xls, make_xlsx

INVOICE_ROWS_SHEET = [
    ["Acme Trading Ltd - invoice export"],
    [],
    ["Inv No", "Invoice Date", "Vendor", "Client", "Net Amount", "VAT", "Grand Total", "Currency"],
    ["INV-001", dt.datetime(2024, 3, 15), "Acme Trading Ltd", "Globex", 225, 22.5, 247.5, "USD"],
    ["INV-002", dt.datetime(2024, 3, 16), "Acme Trading Ltd", "Initech", 1000.1, 150.015, 1150.115, "EUR"],
    [None, None, None, None, None, None, None, None],
    ["TOTAL", None, None, None, None, None, 1397.615, None],
]

LINE_ITEMS_SHEET = [
    ["Invoice #", "Date", "Supplier", "Item", "Qty", "Unit Price", "Line Total", "Total"],
    ["B-10", "2024-01-05", "Northwind", "Bolts", 10, 12.5, 125, 225],
    ["B-10", "2024-01-05", "Northwind", "Wire", 5, 20, 100, 225],
    ["B-11", "2024-01-06", "Northwind", "Nuts", 2, 1.25, 2.5, 2.5],
    [None, None, None, "Washers", 4, 0.5, 2, None],  # blank invoice no -> continues B-11
    ["B-10", None, None, "Late extra line", 1, 3, 3, None],  # non-contiguous row of B-10
    [None, None, None, "Total", None, None, 232.5, None],  # footer, not a line item
]


@pytest.mark.parametrize(
    ("header", "field"),
    [
        ("Inv No", "invoice_number"),
        ("Invoice #", "invoice_number"),
        ("Bill No", "invoice_number"),
        ("INVOICE NO.", "invoice_number"),
        ("Invoice Number", "invoice_number"),
        ("Vendor", "supplier_name"),
        ("Bill To", "customer_name"),
        ("Total (BDT)", "total"),
        ("Grand Total", "total"),
        ("VAT", "tax"),
        ("Sub-Total", "subtotal"),
        ("Qty", "quantity"),
        ("Rate", "unit_price"),
        ("Particulars", "description"),
        ("Line Total", "amount"),
        ("Remarks", None),
    ],
)
def test_header_synonyms(header: str, field: str | None) -> None:
    assert map_header(header) == field


def test_cell_to_str_keeps_precision() -> None:
    assert cell_to_str(3.0) == "3"
    assert cell_to_str(1150.115) == "1150.115"
    assert cell_to_str(0.1 + 0.2) == "0.30000000000000004"  # the stored float, not a rounded guess
    assert cell_to_str(dt.datetime(2024, 3, 15)) == "2024-03-15"
    assert cell_to_str(float("nan")) == ""
    assert cell_to_str(None) == ""


def test_xlsx_multi_sheet_both_layouts(tmp_path: Path) -> None:
    path = make_xlsx(tmp_path / "book.xlsx", {"Invoices": INVOICE_ROWS_SHEET, "Lines": LINE_ITEMS_SHEET, "Notes": [["free text only"]]})
    with open_reader(path, "xlsx", IngestionOptions()) as reader:
        assert isinstance(reader, SpreadsheetReader)
        sheets = list(reader.sheets())
    assert reader.page_count == 3
    invoices, lines, notes = sheets

    assert invoices.page.method == "spreadsheet" and invoices.page.label == "Invoices"
    assert invoices.header_row == 3 and invoices.layout == "invoice_rows"
    assert [r.fields["invoice_number"] for r in invoices.records] == ["INV-001", "INV-002"]  # TOTAL footer skipped
    first = invoices.records[0]
    assert first.fields == {
        "invoice_number": "INV-001", "invoice_date": "2024-03-15", "supplier_name": "Acme Trading Ltd",
        "customer_name": "Globex", "subtotal": "225", "tax": "22.5", "total": "247.5", "currency": "USD",
    }
    assert first.source_ref == "Invoices!row 4"
    assert invoices.records[1].fields["total"] == "1150.115"

    assert lines.layout == "line_items"
    b10, b11 = lines.records
    assert b10.fields == {"invoice_number": "B-10", "invoice_date": "2024-01-05", "supplier_name": "Northwind", "total": "225"}
    assert [li["description"] for li in b10.line_items] == ["Bolts", "Wire", "Late extra line"]
    assert b10.line_items[0] == {"description": "Bolts", "quantity": "10", "unit_price": "12.5", "amount": "125"}
    assert b10.source_ref == "Lines!rows 2-6"
    assert [li["description"] for li in b11.line_items] == ["Nuts", "Washers"]

    assert notes.records == [] and notes.layout is None
    assert "no header row" in notes.page.warnings[0]
    assert "free text only" in notes.page.text
    assert "INV-002" in invoices.page.text and " | " in invoices.page.text


def test_pages_iterator_yields_one_page_per_sheet(tmp_path: Path) -> None:
    path = make_xlsx(tmp_path / "book.xlsx", {"A": INVOICE_ROWS_SHEET, "B": LINE_ITEMS_SHEET})
    with open_reader(path, "xlsx", IngestionOptions()) as reader:
        pages = list(reader.pages())
    assert [(p.page_number, p.label) for p in pages] == [(1, "A"), (2, "B")]


def test_amount_column_means_total_without_line_columns(tmp_path: Path) -> None:
    path = make_xlsx(tmp_path / "simple.xlsx", {"S": [["Invoice No", "Supplier", "Amount"], ["X-1", "Acme", 99.5]]})
    with open_reader(path, "xlsx", IngestionOptions()) as reader:
        (sheet,) = reader.sheets()
    assert sheet.records[0].fields["total"] == "99.5"


def test_xls_legacy_workbook(tmp_path: Path) -> None:
    path = make_xls(
        tmp_path / "legacy.xls",
        {
            "Jan": [["Bill No", "Bill Date", "Seller", "Total"], ["L-1", dt.date(2023, 12, 31), "Old Co", 410.25]],
            "Feb": [["Bill No", "Bill Date", "Seller", "Total"], ["L-2", dt.date(2024, 2, 1), "Old Co", 7]],
        },
    )
    with open_reader(path, "xls", IngestionOptions()) as reader:
        sheets = list(reader.sheets())
    assert [s.page.label for s in sheets] == ["Jan", "Feb"]
    assert sheets[0].records[0].fields == {"invoice_number": "L-1", "invoice_date": "2023-12-31", "supplier_name": "Old Co", "total": "410.25"}
    assert sheets[1].records[0].fields["total"] == "7"


@pytest.mark.parametrize(
    ("content", "encoding", "expected_encoding", "delimiter"),
    [
        ("Invoice No,Supplier,Total\nC-1,Café Ltd,\"1,250.00\"\n", "utf-8", "utf-8", ","),
        ("Invoice No;Supplier;Total\nC-1;Café Ltd;1250,00\n", "utf-8-sig", "utf-8-sig", ";"),
        ("Invoice No\tSupplier\tTotal\nC-1\tCafé Ltd\t€1250.00\n", "cp1252", "cp1252", "\t"),
        ("Invoice No|Supplier|Total\nC-1|Café Ltd|1250.00\n", "utf-16", "utf-16", "|"),
    ],
)
def test_csv_encodings_and_delimiters(tmp_path: Path, content: str, encoding: str, expected_encoding: str, delimiter: str) -> None:
    path = tmp_path / "data.csv"
    path.write_bytes(content.encode(encoding))
    with open_reader(path, "csv", IngestionOptions()) as reader:
        (sheet,) = reader.sheets()
    assert reader.encoding == expected_encoding
    assert reader.delimiter == delimiter
    record = sheet.records[0]
    assert record.fields["invoice_number"] == "C-1"
    assert record.fields["supplier_name"] == "Café Ltd"
    assert record.fields["total"] in {"1,250.00", "1250,00", "€1250.00", "1250.00"}


def test_csv_latin1_fallback() -> None:
    # 0x8D is undefined in cp1252, so only latin-1 can decode it.
    text, encoding = decode_text("Supplier\nA".encode() + b"\x8d")
    assert encoding == "latin-1" and text.endswith("\x8d")


def test_sniff_delimiter_ignores_quoted_commas() -> None:
    assert sniff_delimiter('a;b;c\n"1,5";"2,5";3\n"x";"y";"z"\n') == ";"
    assert sniff_delimiter("single column\nvalue\n") == ","


def test_empty_csv(tmp_path: Path) -> None:
    path = tmp_path / "empty.csv"
    path.write_text(",,,\n , ,\n\n", encoding="utf-8")
    with pytest.raises(EmptyDocumentError):
        open_reader(path, "csv", IngestionOptions())


def test_empty_workbook(tmp_path: Path) -> None:
    path = make_xlsx(tmp_path / "empty.xlsx", {"Sheet1": []})
    with pytest.raises(EmptyDocumentError):
        open_reader(path, "xlsx", IngestionOptions())


def test_corrupted_xlsx(tmp_path: Path) -> None:
    path = tmp_path / "broken.xlsx"
    path.write_bytes(b"PK\x03\x04" + b"\x00garbage" * 50)
    with pytest.raises(CorruptedFileError, match="XLSX"):
        open_reader(path, "xlsx", IngestionOptions())


def test_corrupted_xls(tmp_path: Path) -> None:
    path = tmp_path / "broken.xls"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600)
    with pytest.raises(CorruptedFileError, match="XLS"):
        open_reader(path, "xls", IngestionOptions())


def test_excel_error_classifies_encryption() -> None:
    assert isinstance(_excel_error(xlrd.XLRDError("Workbook is encrypted"), "xls"), EncryptedFileError)
    assert isinstance(_excel_error(KeyError("xl/workbook.xml"), "xlsx"), CorruptedFileError)
