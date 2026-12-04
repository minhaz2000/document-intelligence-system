"""Image ingestion (JPEG, PNG, multi-frame TIFF): every frame is one page and is OCR'd."""

from __future__ import annotations

import warnings
from collections.abc import Iterator
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from app.ingestion.base import IngestionOptions, PageResult
from app.ingestion.errors import CorruptedFileError, EmptyDocumentError, OcrUnavailableError
from app.ingestion.ocr import OcrEngine


class ImageReader:
    """Streams one OCR'd ``PageResult`` per image frame. Use as a context manager."""

    def __init__(self, path: Path, options: IngestionOptions) -> None:
        if options.ocr is None or not options.ocr.available:
            raise OcrUnavailableError("Image files need OCR but Tesseract is not available (set TESSERACT_CMD)")
        self.path = Path(path)
        self._ocr: OcrEngine = options.ocr
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                self._image = Image.open(self.path)
                self.page_count = getattr(self._image, "n_frames", 1)
        except (UnidentifiedImageError, Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
            raise CorruptedFileError(f"Image cannot be opened: {exc}") from exc
        except (OSError, SyntaxError, ValueError) as exc:
            raise CorruptedFileError(f"Image is corrupted: {exc}") from exc
        if self.page_count < 1:
            self.close()
            raise EmptyDocumentError("Image has no frames")

    def __enter__(self) -> ImageReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying image file."""
        if getattr(self, "_image", None) is not None:
            self._image.close()
            self._image = None

    def _load_frame(self, index: int) -> Image.Image:
        try:
            self._image.seek(index)
            frame = self._image.copy()  # forces a full decode, so truncation is caught here
            frame.load()
        except (OSError, SyntaxError, ValueError, EOFError) as exc:
            raise CorruptedFileError(f"Image frame {index + 1} is corrupted or truncated: {exc}") from exc
        return ImageOps.exif_transpose(frame) if index == 0 else frame

    def read_page(self, index: int) -> PageResult:
        """OCR frame ``index`` (0-based)."""
        frame = self._load_frame(index)
        try:
            ocr_result = self._ocr.recognize(frame)
        finally:
            frame.close()
        return PageResult(page_number=index + 1, text=ocr_result.text, method="ocr", ocr_confidence=ocr_result.confidence)

    def pages(self) -> Iterator[PageResult]:
        """Yield every frame in order."""
        for index in range(self.page_count):
            yield self.read_page(index)
