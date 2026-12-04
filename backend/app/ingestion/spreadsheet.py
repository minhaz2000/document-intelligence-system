"""Spreadsheet ingestion: XLSX (openpyxl), XLS (xlrd) and CSV (encoding + delimiter sniffing).

Every sheet becomes one page whose text is the sheet's non-empty rows. On each sheet a header row is
detected and its columns are mapped to invoice fields through a synonym table. Two layouts are
supported:

* ``invoice_rows`` - one row per invoice;
* ``line_items`` - one row per line item, grouped by invoice number (rows with an empty invoice
  number continue the invoice above them).

Values stay raw strings here; normalisation to dates/decimals happens in the extraction step.
"""

from __future__ import annotations

import codecs
import csv
import io
import math
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from app.ingestion.base import PageResult
from app.ingestion.errors import CorruptedFileError, EmptyDocumentError, EncryptedFileError, IngestionError

HEADER_SCAN_ROWS = 20
MIN_HEADER_MATCHES = 2
CSV_ENCODINGS = ("utf-8", "cp1252", "latin-1")
CSV_DELIMITERS = (",", ";", "\t", "|")
CSV_SNIFF_LINES = 50

INVOICE_FIELDS = ("invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency")
LINE_FIELDS = ("description", "quantity", "unit_price", "amount")

# Normalised header text -> field. Headers are normalised by ``normalize_header``.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "invoice_number": (
        "invoice number", "invoice no", "inv no", "invoice", "invoice id", "inv number", "inv",
        "bill no", "bill number", "invoice ref", "invoice reference", "document no", "doc no", "reference no",
    ),
    "invoice_date": ("invoice date", "date", "inv date", "bill date", "issue date", "date of issue", "issued", "invoice dt"),
    "supplier_name": (
        "supplier", "supplier name", "vendor", "vendor name", "seller", "seller name", "from",
        "billed by", "company", "company name", "issuer",
    ),
    "customer_name": ("customer", "customer name", "client", "client name", "bill to", "billed to", "buyer", "buyer name", "sold to"),
    "subtotal": ("subtotal", "sub total", "net amount", "net", "net total", "amount before tax", "total before tax", "taxable amount"),
    "tax": ("tax", "vat", "gst", "tax amount", "vat amount", "gst amount", "sales tax", "total tax"),
    "total": ("total", "grand total", "total amount", "invoice total", "invoice amount", "amount due", "total due", "gross amount", "total payable", "balance due"),
    "currency": ("currency", "curr", "ccy", "currency code"),
    "description": ("description", "item", "item description", "items", "product", "product name", "service", "particulars", "details", "item name"),
    "quantity": ("quantity", "qty", "units", "unit qty", "no of units", "pcs"),
    "unit_price": ("unit price", "price", "rate", "unit cost", "price per unit", "unit rate", "each"),
    "amount": ("amount", "line total", "line amount", "item total", "ext price", "extended price", "line value", "value"),
}
HEADER_TO_FIELD = {synonym: field_name for field_name, synonyms in SYNONYMS.items() for synonym in synonyms}

_SUMMARY_LABELS = frozenset({"total", "subtotal", "sub total", "grand total", "tax", "vat", "gst", "amount due", "balance due"})
_BRACKETED = re.compile(r"[\(\[].*?[\)\]]")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


@dataclass
class SpreadsheetRecord:
    """One invoice found in a sheet, with raw string values."""

    sheet: str
    row_start: int  # 1-based sheet rows
    row_end: int
    layout: str  # invoice_rows | line_items
    fields: dict[str, str] = field(default_factory=dict)
    line_items: list[dict[str, str]] = field(default_factory=list)

    @property
    def source_ref(self) -> str:
        """Human-readable location, e.g. ``Sheet1!rows 2-5``."""
        rows = f"row {self.row_start}" if self.row_start == self.row_end else f"rows {self.row_start}-{self.row_end}"
        return f"{self.sheet}!{rows}"


@dataclass
class SheetResult:
    """A sheet as a page plus the invoices found in it."""

    page: PageResult
    header_row: int | None  # 1-based
    columns: dict[str, int]  # field -> 0-based column index
    layout: str | None
    records: list[SpreadsheetRecord]


def normalize_header(value: str) -> str:
    """Lowercase, drop bracketed parts like "(BDT)", turn '#' into 'no', collapse non-alphanumerics."""
    text = _BRACKETED.sub(" ", value.lower()).replace("#", " no ").replace("nº", " no ")
    return _NON_ALNUM.sub(" ", text).strip()


def map_header(value: str) -> str | None:
    """Map one header cell to an invoice field, or None."""
    norm = normalize_header(value)
    if norm in HEADER_TO_FIELD:
        return HEADER_TO_FIELD[norm]
    # "Invoice No." -> "invoice no"; "Total (incl. VAT)" handled by bracket removal; try dropping a trailing "no"/"s"
    for candidate in (norm.removesuffix(" no"), norm.rstrip("s")):
        if candidate in HEADER_TO_FIELD:
            return HEADER_TO_FIELD[candidate]
    return None


def cell_to_str(value: Any) -> str:
    """Render a cell as text without losing precision: dates as ISO, numbers without float noise."""
    if value is None or value is pd.NaT:
        return ""
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return ""
        if value.is_integer():
            return str(int(value))
        return format(Decimal(repr(value)), "f")
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time(0) else value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value).strip()


def detect_header(grid: list[list[str]]) -> tuple[int | None, dict[str, int]]:
    """Find the header row among the first rows: the one mapping the most distinct fields (>= 2)."""
    best_row, best_columns = None, {}
    for index, row in enumerate(grid[:HEADER_SCAN_ROWS]):
        columns: dict[str, int] = {}
        for col, cell in enumerate(row):
            mapped = map_header(cell) if cell else None
            if mapped and mapped not in columns:
                columns[mapped] = col
        if len(columns) >= MIN_HEADER_MATCHES and len(columns) > len(best_columns):
            best_row, best_columns = index, columns
    return best_row, best_columns


def _value(row: list[str], col: int | None) -> str:
    return row[col].strip() if col is not None and col < len(row) else ""


def _is_summary_row(line: dict[str, str]) -> bool:
    """Footer rows like "Total | | | 1,200" are not line items."""
    label = normalize_header(line.get("description", ""))
    return label in _SUMMARY_LABELS and not line.get("quantity")


def extract_records(sheet: str, grid: list[list[str]], header_row: int, columns: dict[str, int]) -> tuple[str, list[SpreadsheetRecord]]:
    """Turn the data rows below ``header_row`` into invoice records. Returns (layout, records)."""
    has_line_columns = any(name in columns for name in ("description", "quantity", "unit_price"))
    if not has_line_columns and "amount" in columns and "total" not in columns:
        columns = {**columns, "total": columns["amount"]}
    data = [(header_row + 2 + offset, row) for offset, row in enumerate(grid[header_row + 1 :]) if any(row)]

    if not has_line_columns:
        records = []
        for row_number, row in data:
            fields = {name: _value(row, columns.get(name)) for name in INVOICE_FIELDS}
            fields = {k: v for k, v in fields.items() if v}
            if normalize_header(fields.get("invoice_number", "")) in _SUMMARY_LABELS:
                continue  # footer such as "TOTAL | | | 1,397.62"
            if any(fields.get(key) for key in ("invoice_number", "supplier_name", "invoice_date")):
                records.append(SpreadsheetRecord(sheet, row_number, row_number, "invoice_rows", fields))
        return "invoice_rows", records

    groups: dict[str, SpreadsheetRecord] = {}
    current: SpreadsheetRecord | None = None
    for row_number, row in data:
        line = {name: _value(row, columns.get(name)) for name in LINE_FIELDS}
        line = {k: v for k, v in line.items() if v}
        if _is_summary_row(line):
            continue
        number = _value(row, columns.get("invoice_number"))
        key = number or ("" if "invoice_number" not in columns else None)
        if key is None:  # blank invoice number: continuation of the invoice above
            if current is None:
                continue
        else:
            current = groups.get(key)
            if current is None:
                current = groups[key] = SpreadsheetRecord(sheet, row_number, row_number, "line_items")
        current.row_end = max(current.row_end, row_number)
        for name in INVOICE_FIELDS:
            value = _value(row, columns.get(name))
            if value and name not in current.fields:
                current.fields[name] = value
        if any(line.get(key) for key in ("description", "quantity", "unit_price")):
            current.line_items.append(line)
    return "line_items", list(groups.values())


def grid_text(grid: list[list[str]]) -> str:
    """Plain-text rendering of a sheet: non-empty rows, cells separated by " | "."""
    lines = []
    for row in grid:
        cells = list(row)
        while cells and not cells[-1]:
            cells.pop()
        if any(cells):
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def analyse_sheet(name: str, grid: list[list[str]], page_number: int) -> SheetResult:
    """Build the page text and invoice records for one sheet grid."""
    page = PageResult(page_number=page_number, text=grid_text(grid), method="spreadsheet", label=name)
    header_row, columns = detect_header(grid)
    if header_row is None:
        page.warnings.append("no header row with known invoice columns found")
        return SheetResult(page, None, {}, None, [])
    layout, records = extract_records(name, grid, header_row, columns)
    return SheetResult(page, header_row + 1, columns, layout, records)


# --- readers --------------------------------------------------------------------------------------


def decode_text(data: bytes) -> tuple[str, str]:
    """Decode CSV bytes: BOM-marked UTF-8/UTF-16 first, then utf-8, cp1252, latin-1. Returns (text, encoding)."""
    if data.startswith(codecs.BOM_UTF8):
        return data.decode("utf-8-sig"), "utf-8-sig"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16"), "utf-16"
    for encoding in CSV_ENCODINGS:
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise CorruptedFileError("CSV text encoding could not be determined")  # unreachable: latin-1 accepts all bytes


def sniff_delimiter(text: str) -> str:
    """Pick the delimiter that splits the first lines into the most columns, consistently (>= 80% of rows)."""
    lines = [line for line in text.splitlines()[:CSV_SNIFF_LINES] if line.strip()]
    best, best_key = ",", (False, 0, 0)
    for delimiter in CSV_DELIMITERS:
        widths = [len(row) for row in csv.reader(lines, delimiter=delimiter)]
        if not widths:
            continue
        width, freq = Counter(widths).most_common(1)[0]
        key = (freq / len(widths) >= 0.8 and width > 1, width, freq)
        if key > best_key:
            best, best_key = delimiter, key
    return best


def read_csv_grid(path: Path) -> tuple[list[list[str]], str, str]:
    """Read a CSV file into a grid of stripped strings. Returns (grid, encoding, delimiter)."""
    text, encoding = decode_text(Path(path).read_bytes())
    delimiter = sniff_delimiter(text)
    try:
        grid = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
    except csv.Error as exc:
        raise CorruptedFileError(f"CSV cannot be parsed: {exc}") from exc
    return grid, encoding, delimiter


def _excel_error(exc: Exception, file_type: str) -> IngestionError:
    message = str(exc)
    if "encrypt" in message.lower() or "password" in message.lower():
        return EncryptedFileError(f"{file_type.upper()} workbook is password protected")
    return CorruptedFileError(f"{file_type.upper()} workbook cannot be read: {type(exc).__name__}: {message}")


def read_excel_grids(path: Path, file_type: str) -> list[tuple[str, list[list[str]]]]:
    """Read every sheet of an XLSX/XLS workbook as (name, grid of strings)."""
    engine = "openpyxl" if file_type == "xlsx" else "xlrd"
    try:
        with pd.ExcelFile(path, engine=engine) as workbook:
            sheets = []
            for name in workbook.sheet_names:
                frame = workbook.parse(name, header=None, dtype=object)
                grid = [[cell_to_str(v) for v in row] for row in frame.itertuples(index=False, name=None)]
                sheets.append((str(name), grid))
    except IngestionError:
        raise
    except Exception as exc:  # openpyxl/xlrd/zipfile raise a variety of errors for broken files
        raise _excel_error(exc, file_type) from exc
    return sheets


class SpreadsheetReader:
    """Reads a workbook or CSV; each sheet is one page. Use as a context manager."""

    def __init__(self, path: Path, file_type: str) -> None:
        self.path = Path(path)
        self.file_type = file_type
        self.encoding: str | None = None
        self.delimiter: str | None = None
        if file_type == "csv":
            grid, self.encoding, self.delimiter = read_csv_grid(self.path)
            self._sheets = [(self.path.stem or "csv", grid)]
        elif file_type in ("xlsx", "xls"):
            self._sheets = read_excel_grids(self.path, file_type)
        else:
            raise ValueError(f"Not a spreadsheet type: {file_type}")
        if not any(any(cell for cell in row) for _, grid in self._sheets for row in grid):
            raise EmptyDocumentError("Spreadsheet contains no data")
        self.page_count = len(self._sheets)

    def __enter__(self) -> SpreadsheetReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Nothing to release: sheets are read eagerly at open time."""

    def sheets(self) -> Iterator[SheetResult]:
        """Yield each sheet's page and invoice records."""
        for index, (name, grid) in enumerate(self._sheets):
            yield analyse_sheet(name, grid, index + 1)

    def pages(self) -> Iterator[PageResult]:
        """Yield each sheet as a page."""
        for sheet in self.sheets():
            yield sheet.page
