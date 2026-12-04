"""Anti-hallucination check: every extracted scalar must be traceable to the source text.

Matching is tolerant of formatting, not of content:

* text fields - casefolded, punctuation/whitespace runs collapsed, then substring match;
* amounts/quantities - the value must equal some number in the text under any separator convention
  ("1,234.50", "1.234,50", "1234.5" all ground 1234.50);
* dates - the value must equal some date written in the text in any supported format;
* currency - the ISO code, or a symbol/word that maps to it ("৳", "Tk", "€"), must occur in the text.

Ungrounded values are set to null with confidence 0 and reported as ``UNGROUNDED_VALUE`` issues.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.extraction.normalize import amounts_in_text, currencies_in_text, date_candidates, normalize_text
from app.schemas import INVOICE_SCALAR_FIELDS, LINE_ITEM_FIELDS, InvoiceExtraction, IssueData

_NUMERIC_FIELDS = frozenset({"subtotal", "tax", "total", "quantity", "unit_price", "amount"})


@dataclass
class SourceIndex:
    """Pre-computed lookups over one source text, so many values can be checked cheaply."""

    text: str
    normalized: str = field(init=False)
    amounts: set[Decimal] = field(init=False)
    dates: set[date] = field(init=False)
    currencies: set[str] = field(init=False)

    def __post_init__(self) -> None:
        self.normalized = f" {normalize_text(self.text)} "
        self.amounts = amounts_in_text(self.text)
        self.dates = set(date_candidates(self.text))
        self.currencies = set(currencies_in_text(self.text))

    def contains(self, field_name: str, value: object) -> bool:
        """True when ``value`` for ``field_name`` can be found in the text."""
        if value is None:
            return True
        if field_name in _NUMERIC_FIELDS:
            return Decimal(value).normalize() in self.amounts  # type: ignore[arg-type]
        if isinstance(value, date):
            return value in self.dates
        if field_name == "currency":
            return str(value).upper() in self.currencies
        needle = normalize_text(str(value))
        return bool(needle) and f" {needle} " in self.normalized


def _issue(field_name: str, value: object) -> IssueData:
    return IssueData(
        code="UNGROUNDED_VALUE",
        severity="warning",
        field=field_name,
        message=f"Extracted value for '{field_name}' does not appear in the document text and was removed",
        expected="value present in source text",
        actual=str(value),
    )


def ground_extraction(extraction: InvoiceExtraction, source_text: str) -> tuple[InvoiceExtraction, list[IssueData]]:
    """Return a copy of ``extraction`` with ungrounded values nulled (confidence 0) and the issues found."""
    index = SourceIndex(source_text)
    result = extraction.model_copy(deep=True)
    issues: list[IssueData] = []

    for name in INVOICE_SCALAR_FIELDS:
        value = getattr(result, name)
        if not index.contains(name, value):
            issues.append(_issue(name, value))
            setattr(result, name, None)
            result.field_confidence[name] = 0.0

    kept = []
    for position, item in enumerate(result.line_items):
        for name in LINE_ITEM_FIELDS:
            value = getattr(item, name)
            if not index.contains(name, value):
                issues.append(_issue(f"line_items[{position}].{name}", value))
                setattr(item, name, None)
        if not item.is_empty():
            kept.append(item)
    result.line_items = kept
    return result, issues
