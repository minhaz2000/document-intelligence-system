"""Split a multi-page document into invoice segments.

A page starts a new invoice when its top lines contain an invoice header keyword ("Invoice",
"Tax Invoice", "Bill") *and* an invoice number different from the one of the current segment. A page
that repeats the current number (page 2 of the same invoice) or has no number continues the segment.
Works as a generator so a ~1000-page document is segmented while its pages stream in.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from app.extraction.rule_extractor import find_invoice_number
from app.ingestion.base import PageResult

HEADER_LINES = 15  # how many lines from the top of a page count as its header
_HEADER_KEYWORD = re.compile(r"\b(?:tax\s+)?invoice\b|\bbill\s+(?:no|number|#)|\binv\b", re.IGNORECASE)


@dataclass
class Segment:
    """Consecutive pages that hold one invoice."""

    index: int
    pages: list[PageResult] = field(default_factory=list)
    invoice_number_hint: str | None = None  # number seen in the first page header, if any

    @property
    def page_start(self) -> int:
        """First page number (1-based)."""
        return self.pages[0].page_number

    @property
    def page_end(self) -> int:
        """Last page number (1-based)."""
        return self.pages[-1].page_number

    @property
    def text(self) -> str:
        """Text of all pages, separated by blank lines."""
        return "\n\n".join(page.text for page in self.pages)

    @property
    def tables(self) -> list[list[list[str]]]:
        """Tables of all pages, in order."""
        return [table for page in self.pages for table in page.tables]

    @property
    def ocr_confidence(self) -> float | None:
        """Lowest OCR confidence among OCR'd pages; None when no page was OCR'd."""
        values = [page.ocr_confidence for page in self.pages if page.method == "ocr" and page.ocr_confidence is not None]
        return min(values) if values else None


def _number_key(number: str | None) -> str | None:
    return re.sub(r"[^A-Z0-9]", "", number.upper()) if number else None


def header_invoice_number(text: str) -> str | None:
    """Invoice number announced in the page header, or None if the header has no invoice keyword/number."""
    header = "\n".join(line for line in text.splitlines() if line.strip())
    header = "\n".join(header.splitlines()[:HEADER_LINES])
    if not _HEADER_KEYWORD.search(header):
        return None
    return find_invoice_number(header)


def segment_pages(pages: Iterable[PageResult]) -> Iterator[Segment]:
    """Group pages into invoice segments, yielding each segment as soon as the next one starts."""
    current: Segment | None = None
    for page in pages:
        number = header_invoice_number(page.text)
        starts_new = current is None or (number is not None and _number_key(number) != _number_key(current.invoice_number_hint))
        if starts_new:
            if current is not None and current.pages:
                yield current
            current = Segment(index=0 if current is None else current.index + 1, invoice_number_hint=number)
        current.pages.append(page)
    if current is not None and current.pages:
        yield current
