"""PDF ingestion: digital text layer, scanned pages via OCR, mixed files and broken files."""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from app.config import Settings
from app.ingestion import IngestionOptions, OcrEngine, open_reader, options_from_settings
from app.ingestion.errors import CorruptedFileError, EmptyDocumentError, EncryptedFileError
from app.ingestion.pdf import PdfReader
from tests.factories import (
    make_mixed_pdf,
    make_scanned_pdf,
    make_text_pdf,
    make_zero_page_pdf,
    render_text_image,
)


def test_digital_pdf_uses_text_layer_and_tables(tmp_path: Path) -> None:
    path = make_text_pdf(tmp_path / "digital.pdf")
    with open_reader(path, "pdf", IngestionOptions()) as reader:
        pages = list(reader.pages())
    assert reader.page_count == 1
    page = pages[0]
    assert page.method == "text"
    assert page.ocr_confidence is None
    assert "INV-2024-0042" in page.text and "Acme Trading Ltd" in page.text
    assert page.char_count == len(page.text.strip()) > 100
    assert page.tables == [[["Description", "Qty", "Unit Price", "Amount"], ["Steel bolts", "10", "12.50", "125.00"], ["Copper wire", "5", "20.00", "100.00"]]]


def test_multi_page_pdf_is_streamed_lazily(tmp_path: Path) -> None:
    pages = [[f"Invoice No: INV-{n:04d}", "Supplier: Acme Trading Ltd", "Total: 10.00"] for n in range(5)]
    path = make_text_pdf(tmp_path / "multi.pdf", pages=pages, with_table=False)
    with PdfReader(path, IngestionOptions()) as reader:
        stream = reader.pages()
        assert inspect.isgenerator(stream)
        assert reader.page_count == 5
        first = next(stream)
        assert first.page_number == 1 and "INV-0000" in first.text
        rest = list(stream)
    assert [p.page_number for p in rest] == [2, 3, 4, 5]
    assert "INV-0004" in rest[-1].text


def test_scanned_page_without_ocr_keeps_warning(tmp_path: Path) -> None:
    path = make_scanned_pdf(tmp_path / "scan.pdf", [render_text_image()])
    with open_reader(path, "pdf", IngestionOptions(ocr=None)) as reader:
        page = next(reader.pages())
    assert page.method == "text" and page.text == ""
    assert "OCR is unavailable" in page.warnings[0]


def test_scanned_pdf_goes_through_ocr(tmp_path: Path, ocr_engine: OcrEngine) -> None:
    path = make_scanned_pdf(tmp_path / "scan.pdf", [render_text_image()])
    with open_reader(path, "pdf", IngestionOptions(ocr=ocr_engine, dpi=200)) as reader:
        page = next(reader.pages())
    assert page.method == "ocr"
    assert page.ocr_confidence is not None and page.ocr_confidence > 0.8
    assert "INV-2024-0042" in page.text
    assert "247.50" in page.text


def test_mixed_pdf_picks_method_per_page(tmp_path: Path, ocr_engine: OcrEngine) -> None:
    scanned = render_text_image(["INVOICE", "Invoice No: INV-2024-0099", "Supplier: Globex Supplies", "Total: 99.00 EUR"])
    path = make_mixed_pdf(tmp_path / "mixed.pdf", scanned)
    with open_reader(path, "pdf", IngestionOptions(ocr=ocr_engine, dpi=200)) as reader:
        pages = list(reader.pages())
    assert [p.method for p in pages] == ["text", "ocr"]
    assert "INV-2024-0042" in pages[0].text
    assert "INV-2024-0099" in pages[1].text


def test_threshold_is_configurable(tmp_path: Path, ocr_engine: OcrEngine) -> None:
    path = make_text_pdf(tmp_path / "short.pdf", pages=[["Total: 5.00"]], with_table=False)
    with open_reader(path, "pdf", IngestionOptions(ocr=ocr_engine, text_threshold=5, dpi=150)) as reader:
        assert next(reader.pages()).method == "text"
    with open_reader(path, "pdf", IngestionOptions(ocr=ocr_engine, text_threshold=500, dpi=150)) as reader:
        page = next(reader.pages())
    assert page.method == "ocr" and "5.00" in page.text


def test_options_from_settings(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, tesseract_cmd=str(tmp_path / "missing.exe"), ocr_text_threshold=12, ocr_dpi=150)
    options = options_from_settings(settings)
    assert options.text_threshold == 12 and options.dpi == 150
    assert options.ocr is not None and options.ocr.available is False


def test_encrypted_pdf(tmp_path: Path) -> None:
    path = make_mixed_pdf(tmp_path / "locked.pdf", render_text_image(["x"], width=300), encrypt="secret")
    with pytest.raises(EncryptedFileError, match="password"):
        open_reader(path, "pdf", IngestionOptions())


def test_pdf_without_pages(tmp_path: Path) -> None:
    with pytest.raises(EmptyDocumentError, match="no pages"):
        open_reader(make_zero_page_pdf(tmp_path / "zero.pdf"), "pdf", IngestionOptions())


def test_garbage_pdf(tmp_path: Path) -> None:
    path = tmp_path / "garbage.pdf"
    path.write_bytes(b"%PDF-1.4\n" + bytes(range(256)) * 20)
    with pytest.raises(CorruptedFileError, match="corrupted"):
        open_reader(path, "pdf", IngestionOptions())


def test_truncated_pdf(tmp_path: Path) -> None:
    full = make_text_pdf(tmp_path / "full.pdf").read_bytes()
    path = tmp_path / "truncated.pdf"
    path.write_bytes(full[: len(full) // 4])
    with pytest.raises(CorruptedFileError):
        open_reader(path, "pdf", IngestionOptions())

