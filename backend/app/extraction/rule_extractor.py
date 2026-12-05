"""Rule-based invoice extractor: label regexes + keyword proximity over the segment text.

Used when no LLM is configured, when the LLM fails, and as a cross-check of LLM output. Every value it
returns is copied from the text (then normalised), so it cannot hallucinate; it can only miss or pick
the wrong neighbour, which is why its confidences are below the LLM's.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from decimal import Decimal
from typing import TYPE_CHECKING, TypeVar

from app.extraction.normalize import DATE_PATTERN, clean_string, currencies_in_text, parse_amount, parse_date
from app.ingestion.spreadsheet import detect_header, normalize_header
from app.schemas import InvoiceExtraction, LineItemData

if TYPE_CHECKING:  # segmenter imports find_invoice_number from here
    from app.extraction.segmenter import Segment

T = TypeVar("T")

LABELED_CONFIDENCE = 0.8  # value found right after its label
HEURISTIC_CONFIDENCE = 0.5  # value found by position only (e.g. supplier = first line)
LINE_ITEMS_CONFIDENCE = 0.7

_INVOICE_NO_LABEL = re.compile(
    r"\b(?:tax\s+)?(?:invoice|inv|bill)\b\s*(?:no\b\.?|number|num\b\.?|#|nº|id\b|ref\b\.?)?\s*[:#.\-]?\s*", re.IGNORECASE
)
_INVOICE_NO_TOKEN = re.compile(r"[A-Za-z0-9][\w\-/.]*")
_DATE_LABEL = re.compile(r"\b(?:invoice\s+date|date\s+of\s+issue|issue\s+date|bill\s+date|dated|date)\b\s*[:.\-]?\s*", re.IGNORECASE)
_DATE_EXCLUDE = re.compile(r"\b(?:due|delivery|order|ship(?:ping|ped)?|payment|period|from|to)\b", re.IGNORECASE)
_SUPPLIER_LABEL = re.compile(r"\b(?:from|supplier|vendor|seller|billed\s+by|issued\s+by|sold\s+by)\b(?:\s+name)?\s*[:\-]\s*", re.IGNORECASE)
_CUSTOMER_LABEL = re.compile(r"\b(?:bill(?:ed)?\s+to|customer|client|sold\s+to|buyer|ship\s+to)\b(?:\s+name)?\s*[:\-]?\s*", re.IGNORECASE)
_TOTAL_STRONG = re.compile(r"\b(?:grand\s+total|total\s+amount(?:\s+due)?|total\s+due|amount\s+due|total\s+payable|balance\s+due|invoice\s+total|amount\s+payable)\b", re.IGNORECASE)
_TOTAL_PLAIN = re.compile(r"\btotal\b", re.IGNORECASE)
_TOTAL_EXCLUDE = re.compile(r"sub\s*-?\s*total|total\s+(?:tax|vat|gst)|before\s+tax|excl|net\s+total|\btotal\s+(?:qty|quantity|items?)\b", re.IGNORECASE)
_SUBTOTAL_LABEL = re.compile(r"\b(?:sub\s*-?\s*total|net\s+amount|net\s+total|amount\s+before\s+tax|total\s+before\s+tax|taxable\s+amount|total\s+excl\w*\.?\s*(?:tax|vat))\b", re.IGNORECASE)
_TAX_LABEL = re.compile(r"\b(?:tax|vat|gst|total\s+tax|sales\s+tax)\b", re.IGNORECASE)
_TAX_EXCLUDE = re.compile(r"tax\s+invoice|before\s+tax|incl|excl|\b(?:id|no|number|reg\w*|bin|tin)\b|subtotal|sub\s+total|grand\s+total|total\s+(?:amount|due|payable)", re.IGNORECASE)
_PERCENT = re.compile(r"\d+(?:[.,]\d+)?\s*%")
_MONEY = re.compile(r"-?\(?\d[\d,.]*\d\)?|-?\d")
_FIELD_CUT = re.compile(
    r"\s{3,}|\t|\s\|\s|\b(?:bill(?:ed)?\s+to|ship\s+to|invoice(?:\s+(?:no|number|date))?|date|customer|client|from|supplier|vendor|phone|tel|email|address|vat|tax)\b\s*[:#]",
    re.IGNORECASE,
)
_KEYWORD_LINE = re.compile(r"\b(?:tax\s+)?invoice\b|\bbill\b|\breceipt\b|\bpage\s+\d", re.IGNORECASE)
_NOT_A_NAME = re.compile(r"^[\W\d_]*$|@|www\.|https?:|\b(?:date|phone|tel|email|address|bill\s+to|customer|total)\b", re.IGNORECASE)
_LINE_ITEM_ROW = re.compile(r"^(?P<description>.*?[A-Za-z].*?)\s+(?P<quantity>\d[\d,.]*)\s+\D{0,4}?(?P<unit_price>\d[\d,.]*)\s+\D{0,4}?(?P<amount>\d[\d,.]*)\s*$")
_LINE_HEADER = re.compile(r"\b(?:description|item|product|service|particulars)\b.*\b(?:qty|quantity|units?)\b", re.IGNORECASE)


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _cut(value: str) -> str:
    """Keep the part of a line's remainder before the next column / label."""
    match = _FIELD_CUT.search(value)
    return (value[: match.start()] if match else value).strip(" :-#|")


def _labeled(lines: list[str], label: re.Pattern[str], parse: Callable[[str], T | None], exclude: re.Pattern[str] | None = None, last: bool = False) -> T | None:
    """Value right after ``label`` on the same line, or on the next line if the label stands alone."""
    ordered = list(enumerate(lines))
    if last:
        ordered.reverse()
    for index, line in ordered:
        match = label.search(line)
        if not match or (exclude and exclude.search(line)):
            continue
        value = parse(line[match.end() :])
        label_only = not line[match.end() :].strip(" :#.-")
        if value is None and label_only and index + 1 < len(lines):
            value = parse(lines[index + 1])
        if value is not None:
            return value
    return None


def find_invoice_number(text: str) -> str | None:
    """Invoice number after an "Invoice No / Inv # / Bill No" label: a token with at least one digit."""
    for match in _INVOICE_NO_LABEL.finditer(text):
        token = _INVOICE_NO_TOKEN.match(text, match.end())
        if not token:
            continue
        value = token.group().rstrip(".-/")
        if len(value) >= 2 and any(ch.isdigit() for ch in value) and not DATE_PATTERN.fullmatch(value):
            return value
    return None


def _first_date(text: str) -> object:
    match = DATE_PATTERN.search(text)
    return parse_date(match.group()) if match else None


def _last_amount(text: str) -> Decimal | None:
    """Last money-looking number on the line (percentages removed first)."""
    for token in reversed(_MONEY.findall(_PERCENT.sub(" ", text))):
        value = parse_amount(token)
        if value is not None:
            return value
    return None


def _name(text: str) -> str | None:
    value = clean_string(_cut(text))
    if not value or len(value) < 2 or _NOT_A_NAME.search(value):
        return None
    return value


def _supplier_from_header(lines: list[str]) -> str | None:
    """Fallback: the first name-like line at the top of the invoice, ignoring "INVOICE" titles, customer
    lines ("Bill To: ...") and line-item rows. Stops at the line-item table header."""
    for line in lines[:8]:
        if _LINE_HEADER.search(line):
            break
        if _CUSTOMER_LABEL.search(line) or _LINE_ITEM_ROW.match(line):
            continue
        candidate = _KEYWORD_LINE.sub(" ", line)
        if candidate.strip() != line.strip() and not candidate.strip(" :#-|"):
            continue  # line was only a title like "TAX INVOICE"
        if find_invoice_number(line) or DATE_PATTERN.search(line):
            continue
        name = _name(candidate)
        if name and sum(ch.isalpha() for ch in name) >= 3:
            return name
    return None


_SUMMARY_CELLS = frozenset({"total", "subtotal", "sub total", "tax", "vat", "gst", "grand total", "amount due"})


def _cell(row: list[str], index: int | None) -> str:
    return row[index].strip() if index is not None and index < len(row) and row[index] else ""


def _cell_items(table: list[list[str]]) -> list[LineItemData]:
    """Line items from a pdfplumber table whose header maps to description/quantity/price/amount."""
    header, columns = detect_header(table)
    if header is None or "description" not in columns or not ({"amount", "total", "unit_price"} & columns.keys()):
        return []
    amount_col = columns.get("amount", columns.get("total"))
    items = []
    for row in table[header + 1 :]:
        description = _cell(row, columns.get("description"))
        if not description or normalize_header(description) in _SUMMARY_CELLS:
            continue
        item = LineItemData(
            description=clean_string(description),
            quantity=parse_amount(_cell(row, columns.get("quantity"))),
            unit_price=parse_amount(_cell(row, columns.get("unit_price"))),
            amount=parse_amount(_cell(row, amount_col)),
        )
        if item.quantity is not None or item.amount is not None or item.unit_price is not None:
            items.append(item)
    return items


def _text_items(lines: list[str]) -> list[LineItemData]:
    """Line items from text rows "description qty unit_price amount" below a Description/Qty header."""
    start = next((i for i, line in enumerate(lines) if _LINE_HEADER.search(line)), None)
    if start is None:
        return []
    items = []
    for line in lines[start + 1 :]:
        if _SUBTOTAL_LABEL.search(line) or _TOTAL_PLAIN.search(line) or _TOTAL_STRONG.search(line):
            break
        match = _LINE_ITEM_ROW.match(line)
        if match:
            items.append(
                LineItemData(
                    description=clean_string(match["description"]),
                    quantity=parse_amount(match["quantity"]),
                    unit_price=parse_amount(match["unit_price"]),
                    amount=parse_amount(match["amount"]),
                )
            )
    return items


def extract_line_items(segment: Segment) -> list[LineItemData]:
    """Line items from the segment's tables if any table qualifies, otherwise from text rows."""
    items = [item for table in segment.tables for item in _cell_items(table)]
    return items or _text_items(_lines(segment.text))


def extract_rules(segment: Segment) -> InvoiceExtraction:
    """Extract one invoice from a segment with regex/keyword rules. Confidences are scaled by OCR confidence."""
    text = segment.text
    lines = _lines(text)
    values: dict[str, object] = {}
    confidence: dict[str, float] = {}

    def put(field: str, value: object, conf: float) -> None:
        if value is not None:
            values[field] = value
            confidence[field] = conf

    put("invoice_number", find_invoice_number(text), LABELED_CONFIDENCE)
    put("invoice_date", _labeled(lines, _DATE_LABEL, _first_date, _DATE_EXCLUDE), LABELED_CONFIDENCE)
    if "invoice_date" not in values:
        put("invoice_date", _first_date(text), HEURISTIC_CONFIDENCE)
    put("supplier_name", _labeled(lines, _SUPPLIER_LABEL, _name), LABELED_CONFIDENCE)
    if "supplier_name" not in values:
        put("supplier_name", _supplier_from_header(lines), HEURISTIC_CONFIDENCE)
    put("customer_name", _labeled(lines, _CUSTOMER_LABEL, _name), LABELED_CONFIDENCE)
    put("subtotal", _labeled(lines, _SUBTOTAL_LABEL, _last_amount), LABELED_CONFIDENCE)
    put("tax", _labeled(lines, _TAX_LABEL, _last_amount, _TAX_EXCLUDE, last=True), LABELED_CONFIDENCE)
    total = _labeled(lines, _TOTAL_STRONG, _last_amount, last=True)
    put("total", total if total is not None else _labeled(lines, _TOTAL_PLAIN, _last_amount, _TOTAL_EXCLUDE, last=True), LABELED_CONFIDENCE)
    currencies = currencies_in_text(text)
    if currencies:
        put("currency", currencies[0], LABELED_CONFIDENCE if len(currencies) == 1 else HEURISTIC_CONFIDENCE)

    line_items = extract_line_items(segment)
    if line_items:
        confidence["line_items"] = LINE_ITEMS_CONFIDENCE

    if segment.ocr_confidence is not None:
        confidence = {key: round(value * segment.ocr_confidence, 4) for key, value in confidence.items()}
    return InvoiceExtraction(
        **values,
        line_items=line_items,
        field_confidence=confidence,
        field_source={field: "rules" for field in confidence},
        extraction_method="rules",
    )
