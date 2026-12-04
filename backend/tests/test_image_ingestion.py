"""Image ingestion: JPEG/PNG and multi-frame TIFF through OCR, plus broken images."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from app.ingestion import IngestionOptions, OcrEngine, open_reader
from app.ingestion.errors import CorruptedFileError, OcrUnavailableError
from tests.factories import degrade, render_text_image


@pytest.mark.parametrize(("suffix", "file_type"), [(".png", "png"), (".jpg", "jpeg")])
def test_single_image(tmp_path: Path, ocr_engine: OcrEngine, suffix: str, file_type: str) -> None:
    path = tmp_path / f"invoice{suffix}"
    render_text_image().convert("RGB").save(path)
    with open_reader(path, file_type, IngestionOptions(ocr=ocr_engine)) as reader:
        pages = list(reader.pages())
    assert reader.page_count == 1
    assert pages[0].method == "ocr"
    assert "INV-2024-0042" in pages[0].text
    assert pages[0].ocr_confidence is not None and pages[0].ocr_confidence > 0.8


def test_multi_frame_tiff(tmp_path: Path, ocr_engine: OcrEngine) -> None:
    frames = [
        render_text_image(["INVOICE", f"Invoice No: INV-7{n}00", "Supplier: Northwind Traders", "Total: 1,500.00 BDT"])
        for n in range(3)
    ]
    frames[2] = degrade(frames[2])  # one poor-quality frame
    path = tmp_path / "batch.tiff"
    frames[0].save(path, save_all=True, append_images=frames[1:], compression="tiff_deflate")
    with open_reader(path, "tiff", IngestionOptions(ocr=ocr_engine)) as reader:
        pages = list(reader.pages())
    assert reader.page_count == 3
    assert [p.page_number for p in pages] == [1, 2, 3]
    for n, page in enumerate(pages):
        assert f"INV-7{n}00" in page.text
        assert "1,500.00" in page.text


def test_images_require_ocr(tmp_path: Path) -> None:
    path = tmp_path / "invoice.png"
    render_text_image(["x"], width=200).save(path)
    with pytest.raises(OcrUnavailableError, match="TESSERACT_CMD"):
        open_reader(path, "png", IngestionOptions(ocr=OcrEngine(str(tmp_path / "missing.exe"))))
    with pytest.raises(OcrUnavailableError):
        open_reader(path, "png", IngestionOptions(ocr=None))


def test_truncated_image(tmp_path: Path, ocr_engine: OcrEngine) -> None:
    source = tmp_path / "full.png"
    render_text_image().save(source)
    data = source.read_bytes()
    path = tmp_path / "truncated.png"
    path.write_bytes(data[: len(data) // 2])
    with open_reader(path, "png", IngestionOptions(ocr=ocr_engine)) as reader:
        with pytest.raises(CorruptedFileError, match="truncated"):
            list(reader.pages())


def test_garbage_after_image_magic(tmp_path: Path, ocr_engine: OcrEngine) -> None:
    path = tmp_path / "bad.jpg"
    path.write_bytes(b"\xff\xd8\xff" + b"\x00" * 64)
    with pytest.raises(CorruptedFileError):
        open_reader(path, "jpeg", IngestionOptions(ocr=ocr_engine))


def test_decompression_bomb_is_rejected(tmp_path: Path, ocr_engine: OcrEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "huge.png"
    Image.new("L", (400, 400), 255).save(path)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    with pytest.raises(CorruptedFileError):
        open_reader(path, "png", IngestionOptions(ocr=ocr_engine))
