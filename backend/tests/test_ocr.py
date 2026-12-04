"""Tesseract OCR engine (real Tesseract; skipped with a reason when it is not installed)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from app.ingestion.ocr import OcrEngine, _data_to_result, resolve_tesseract_cmd
from tests.factories import degrade, render_text_image


def test_resolve_missing_configured_path(tmp_path: Path) -> None:
    assert resolve_tesseract_cmd(str(tmp_path / "nope.exe")) is None
    assert OcrEngine(str(tmp_path / "nope.exe")).available is False


def test_data_to_result_rebuilds_lines_and_confidence() -> None:
    data = {
        "text": ["", "Invoice", "No", "", "Total", "x"],
        "conf": [-1, 90, 80, -1, 70, -1],
        "page_num": [1] * 6,
        "block_num": [1, 1, 1, 1, 2, 2],
        "par_num": [1] * 6,
        "line_num": [1, 1, 1, 1, 1, 1],
    }
    result = _data_to_result(data, "original")
    assert result.text == "Invoice No\nTotal"
    assert result.confidence == 0.8
    assert result.word_count == 3


def test_ocr_clean_image(ocr_engine: OcrEngine) -> None:
    assert ocr_engine.version()
    result = ocr_engine.recognize(render_text_image())
    assert "INV-2024-0042" in result.text
    assert "Acme Trading" in result.text
    assert result.confidence > 0.8
    assert set(result.candidates) == {"original", "preprocessed"}
    assert result.confidence == max(result.candidates.values())


def test_ocr_low_quality_scan(ocr_engine: OcrEngine) -> None:
    noisy = degrade(render_text_image().rotate(2, expand=True, fillcolor=255), noise=30, contrast=0.35)
    result = ocr_engine.recognize(noisy)
    assert "INV-2024-0042" in result.text
    assert "247.50" in result.text


def test_preprocessing_wins_for_small_image(ocr_engine: OcrEngine) -> None:
    clean = render_text_image()
    small = clean.resize((500, round(500 * clean.height / clean.width)))
    result = ocr_engine.recognize(small)
    assert result.variant == "preprocessed"
    assert "upscale" in result.preprocess_steps
    assert result.candidates["preprocessed"] > result.candidates["original"]


def test_osd_fixes_sideways_page(ocr_engine: OcrEngine) -> None:
    sideways = render_text_image().rotate(90, expand=True, fillcolor=255)
    assert ocr_engine.detect_orientation(sideways) in (90, 270)
    result = ocr_engine.recognize(sideways)
    assert result.variant == "preprocessed"
    assert "INV-2024-0042" in result.text


def test_osd_returns_none_for_blank_image(ocr_engine: OcrEngine) -> None:
    assert ocr_engine.detect_orientation(Image.new("L", (400, 400), 255)) is None
