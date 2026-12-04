"""PDF ingestion, one page at a time.

Each page's text layer is read with pdfplumber. When it has fewer than ``text_threshold`` characters
the page is treated as scanned: it is rendered with pypdfium2 (no Poppler needed) and OCR'd. Only one
rendered page image exists at any time and pdfplumber's per-page caches are released after each page,
so memory stays flat for long (~1000-page) files.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError
from pdfplumber.utils.exceptions import PdfminerException
from PIL import Image

from app.ingestion.base import IngestionOptions, PageResult
from app.ingestion.errors import CorruptedFileError, EmptyDocumentError, EncryptedFileError

logger = logging.getLogger(__name__)


def _root_cause(exc: BaseException) -> BaseException:
    """pdfplumber wraps pdfminer errors as ``PdfminerException(original)``: return the original."""
    while isinstance(exc, PdfminerException) and exc.args and isinstance(exc.args[0], BaseException):
        exc = exc.args[0]
    return exc


def _open_error(exc: BaseException) -> Exception:
    """Translate a PDF parser exception into an ingestion error with a readable message."""
    cause = _root_cause(exc)
    text = str(cause).lower()
    if isinstance(cause, PDFPasswordIncorrect) or "password" in text or "encrypt" in text:
        return EncryptedFileError("PDF is password protected")
    detail = str(cause) or type(cause).__name__
    if isinstance(cause, (PDFSyntaxError, EOFError)) or "eof" in text:
        return CorruptedFileError(f"PDF is corrupted or truncated: {detail}")
    return CorruptedFileError(f"PDF cannot be parsed: {type(cause).__name__}: {detail}")


def _clean_tables(raw: list[list[list[str | None]]]) -> list[list[list[str]]]:
    """Replace ``None`` cells with '' and drop fully empty rows."""
    tables = []
    for table in raw:
        rows = [[(cell or "").strip() for cell in row] for row in table]
        rows = [row for row in rows if any(row)]
        if rows:
            tables.append(rows)
    return tables


class PdfReader:
    """Streams ``PageResult`` objects from a PDF. Use as a context manager."""

    def __init__(self, path: Path, options: IngestionOptions) -> None:
        self.path = Path(path)
        self.options = options
        self._render_doc: pdfium.PdfDocument | None = None
        self._pdf: pdfplumber.PDF | None = None
        try:
            self._pdf = pdfplumber.open(self.path)
            self.page_count = len(self._pdf.pages)
        except Exception as exc:  # pdfminer raises many exception types for broken files
            self.close()
            raise _open_error(exc) from exc
        if self.page_count == 0:
            self.close()
            raise EmptyDocumentError("PDF has no pages")

    def __enter__(self) -> PdfReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Close pdfplumber and pypdfium2 handles."""
        if self._pdf is not None:
            self._pdf.close()
            self._pdf = None
        if self._render_doc is not None:
            self._render_doc.close()
            self._render_doc = None

    def _render(self, index: int) -> Image.Image:
        if self._render_doc is None:
            try:
                self._render_doc = pdfium.PdfDocument(str(self.path))
            except pdfium.PdfiumError as exc:
                raise CorruptedFileError(f"PDF page cannot be rendered: {exc}") from exc
        page = self._render_doc[index]
        try:
            bitmap = page.render(scale=self.options.dpi / 72.0, grayscale=True)
            try:
                return bitmap.to_pil().copy()  # to_pil() shares the bitmap buffer, which close() frees
            finally:
                bitmap.close()
        finally:
            page.close()

    def _extract_text(self, index: int) -> tuple[str, list[list[list[str]]], list[str]]:
        page = self._pdf.pages[index]
        warnings: list[str] = []
        try:
            text = page.extract_text() or ""
            tables = _clean_tables(page.extract_tables())
        except Exception as exc:  # a single malformed page must not sink the document
            logger.warning("Text extraction failed on page %d of %s: %s", index + 1, self.path.name, exc)
            text, tables = "", []
            warnings.append(f"text layer unreadable: {type(exc).__name__}")
        finally:
            page.close()  # releases pdfplumber's per-page object cache
        return text, tables, warnings

    def read_page(self, index: int) -> PageResult:
        """Extract one page (0-based ``index``), OCR'ing it when its text layer is too short."""
        text, tables, warnings = self._extract_text(index)
        result = PageResult(page_number=index + 1, text=text, method="text", tables=tables, warnings=warnings)
        if len(text.strip()) >= self.options.text_threshold:
            return result

        ocr = self.options.ocr
        if ocr is None or not ocr.available:
            result.warnings.append("page looks scanned but OCR is unavailable")
            return result
        image = self._render(index)
        try:
            ocr_result = ocr.recognize(image)
        finally:
            image.close()
        if ocr_result.text.strip() or not text.strip():
            result.text = ocr_result.text
            result.method = "ocr"
            result.ocr_confidence = ocr_result.confidence
        return result

    def pages(self) -> Iterator[PageResult]:
        """Yield every page in order."""
        for index in range(self.page_count):
            yield self.read_page(index)
