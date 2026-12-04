"""Shared ingestion types: per-page results, reader options and the reader protocol."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Protocol

from app.ingestion.ocr import OcrEngine


@dataclass
class PageResult:
    """Text extracted from one PDF page, image frame or spreadsheet sheet."""

    page_number: int  # 1-based
    text: str
    method: str  # text | ocr | spreadsheet
    ocr_confidence: float | None = None  # mean word confidence 0..1 when OCR produced the text
    tables: list[list[list[str]]] = field(default_factory=list)  # pdfplumber tables (rows of cells)
    label: str | None = None  # sheet name for spreadsheets
    warnings: list[str] = field(default_factory=list)

    @property
    def char_count(self) -> int:
        """Number of non-whitespace-trimmed characters in ``text``."""
        return len(self.text.strip())


@dataclass(frozen=True)
class IngestionOptions:
    """Knobs that come from settings."""

    ocr: OcrEngine | None = None
    text_threshold: int = 30  # PDF pages with fewer extracted chars are OCR'd
    dpi: int = 300  # render resolution for OCR of PDF pages


class DocumentReader(Protocol):
    """Streams pages of one opened document. Use as a context manager so file handles are released."""

    page_count: int

    def pages(self) -> Iterator[PageResult]:
        """Yield pages one at a time (never holds more than one rendered page image)."""
        ...

    def close(self) -> None:
        """Release file handles."""
        ...

    def __enter__(self) -> DocumentReader: ...

    def __exit__(self, *exc: object) -> None: ...
