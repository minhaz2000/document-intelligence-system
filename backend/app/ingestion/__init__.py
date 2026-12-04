"""Document ingestion: type detection and page-by-page text extraction for every supported format."""

from __future__ import annotations

from pathlib import Path

from app.config import Settings
from app.ingestion.base import DocumentReader, IngestionOptions, PageResult
from app.ingestion.detect import IMAGE_TYPES, SPREADSHEET_TYPES, DetectedType, detect_file_type
from app.ingestion.errors import IngestionError, UnsupportedFileTypeError
from app.ingestion.images import ImageReader
from app.ingestion.ocr import OcrEngine
from app.ingestion.pdf import PdfReader
from app.ingestion.spreadsheet import SpreadsheetReader

__all__ = [
    "DetectedType",
    "DocumentReader",
    "IngestionError",
    "IngestionOptions",
    "OcrEngine",
    "PageResult",
    "detect_file_type",
    "open_reader",
    "options_from_settings",
]


def options_from_settings(settings: Settings) -> IngestionOptions:
    """Build ingestion options (OCR engine, thresholds) from application settings."""
    return IngestionOptions(
        ocr=OcrEngine(settings.tesseract_cmd),
        text_threshold=settings.ocr_text_threshold,
        dpi=settings.ocr_dpi,
    )


def open_reader(path: Path, file_type: str, options: IngestionOptions) -> DocumentReader:
    """Open ``path`` with the reader for ``file_type``. Raises ``IngestionError`` for unusable files."""
    if file_type == "pdf":
        return PdfReader(path, options)
    if file_type in IMAGE_TYPES:
        return ImageReader(path, options)
    if file_type in SPREADSHEET_TYPES:
        return SpreadsheetReader(path, file_type)
    raise UnsupportedFileTypeError(f"No reader for file type '{file_type}'")
