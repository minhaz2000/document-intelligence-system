"""Tesseract OCR via pytesseract.

``OcrEngine.recognize`` OCRs both the original image and the preprocessed one and keeps whichever
has the higher mean word confidence. One ``image_to_data`` call per variant yields both the text
(rebuilt line by line) and the confidences.
"""

from __future__ import annotations

import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pytesseract
from PIL import Image

from app.ingestion.image_preprocess import preprocess, to_grayscale

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 180
_OSD_ROTATE = re.compile(r"Rotate:\s*(\d+)")
_OSD_CONFIDENCE = re.compile(r"Orientation confidence:\s*([\d.]+)")
MIN_OSD_CONFIDENCE = 2.0


@dataclass
class OcrResult:
    """OCR output for one image."""

    text: str
    confidence: float  # mean word confidence 0..1 (0 when no words were found)
    variant: str  # "original" | "preprocessed"
    word_count: int
    candidates: dict[str, float] = field(default_factory=dict)  # variant -> confidence, for the audit trail
    preprocess_steps: list[str] = field(default_factory=list)


def resolve_tesseract_cmd(configured: str | None) -> str | None:
    """Return the Tesseract executable to use: the configured path if it exists, else one on PATH."""
    if configured:
        return configured if Path(configured).is_file() else None
    return shutil.which("tesseract")


def _data_to_result(data: dict[str, list], variant: str) -> OcrResult:
    """Rebuild text (one line per Tesseract line) and the mean confidence from ``image_to_data`` output."""
    lines: dict[tuple[int, int, int, int], list[str]] = {}
    confidences: list[float] = []
    for i, word in enumerate(data["text"]):
        word = (word or "").strip()
        conf = float(data["conf"][i])
        if not word or conf < 0:
            continue
        key = (data["page_num"][i], data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
        confidences.append(conf)
    text = "\n".join(" ".join(words) for _, words in sorted(lines.items()))
    mean = sum(confidences) / len(confidences) / 100.0 if confidences else 0.0
    return OcrResult(text=text, confidence=round(mean, 4), variant=variant, word_count=len(confidences))


class OcrEngine:
    """Thin, configurable wrapper over the Tesseract binary."""

    def __init__(self, tesseract_cmd: str | None = None, lang: str = "eng", timeout: int = DEFAULT_TIMEOUT_SECONDS) -> None:
        self.cmd = resolve_tesseract_cmd(tesseract_cmd)
        self.lang = lang
        self.timeout = timeout
        self._osd_supported: bool | None = None

    @property
    def available(self) -> bool:
        """True when a Tesseract executable was found."""
        return self.cmd is not None

    def _configure(self) -> None:
        pytesseract.pytesseract.tesseract_cmd = self.cmd or "tesseract"

    def version(self) -> str:
        """Tesseract version string (spawns the binary)."""
        self._configure()
        return str(pytesseract.get_tesseract_version())

    def detect_orientation(self, image: Image.Image) -> int | None:
        """Clockwise rotation (0/90/180/270) suggested by Tesseract OSD, or None if OSD is unavailable,
        unsure, or the image has too little text."""
        if not self.available or self._osd_supported is False:
            return None
        self._configure()
        try:
            output = pytesseract.image_to_osd(image, config="--psm 0", timeout=self.timeout)
        except pytesseract.TesseractError as exc:
            if "osd.traineddata" in str(exc).lower():
                self._osd_supported = False
            return None
        except RuntimeError:  # pytesseract timeout
            return None
        self._osd_supported = True
        rotate = _OSD_ROTATE.search(output)
        confidence = _OSD_CONFIDENCE.search(output)
        if not rotate or (confidence and float(confidence.group(1)) < MIN_OSD_CONFIDENCE):
            return None
        return int(rotate.group(1)) % 360

    def _ocr(self, image: Image.Image, variant: str) -> OcrResult:
        self._configure()
        data = pytesseract.image_to_data(
            image, lang=self.lang, config="--psm 3", output_type=pytesseract.Output.DICT, timeout=self.timeout
        )
        return _data_to_result(data, variant)

    def recognize(self, image: Image.Image) -> OcrResult:
        """OCR the original and the preprocessed image; return the variant with higher confidence."""
        if not self.available:
            raise RuntimeError("Tesseract is not available")
        original = self._ocr(to_grayscale(image), "original")
        prepared = preprocess(image, self.detect_orientation)
        processed = self._ocr(prepared.image, "preprocessed")
        best = processed if processed.confidence > original.confidence else original
        best.candidates = {"original": original.confidence, "preprocessed": processed.confidence}
        best.preprocess_steps = prepared.steps
        logger.debug("OCR picked %s (%s)", best.variant, best.candidates)
        return best
