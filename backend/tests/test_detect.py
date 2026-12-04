"""File-type detection by magic bytes, with extension cross-checks."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app.ingestion.detect import OLE2_MAGIC, detect_file_type
from app.ingestion.errors import (
    CorruptedFileError,
    EmptyDocumentError,
    EncryptedFileError,
    FileTypeMismatchError,
    UnsupportedFileTypeError,
)
from tests.factories import make_text_pdf, make_xls, make_xlsx, render_text_image


@pytest.fixture
def samples(tmp_path: Path) -> dict[str, Path]:
    image = render_text_image(["hello"], width=200, font_size=20)
    paths = {
        "pdf": make_text_pdf(tmp_path / "a.pdf"),
        "png": tmp_path / "a.png",
        "jpeg": tmp_path / "a.jpg",
        "tiff": tmp_path / "a.tiff",
        "xlsx": make_xlsx(tmp_path / "a.xlsx", {"S": [["Invoice No", "Total"], ["1", 2]]}),
        "xls": make_xls(tmp_path / "a.xls", {"S": [["Invoice No", "Total"], ["1", 2]]}),
        "csv": tmp_path / "a.csv",
    }
    image.save(paths["png"])
    image.save(paths["jpeg"])
    image.save(paths["tiff"])
    paths["csv"].write_text("Invoice No,Total\nA-1,10\n", encoding="utf-8")
    return paths


@pytest.mark.parametrize(
    ("key", "expected"),
    [("pdf", "pdf"), ("png", "png"), ("jpeg", "jpeg"), ("tiff", "tiff"), ("xlsx", "xlsx"), ("xls", "xls"), ("csv", "csv")],
)
def test_detects_supported_types(samples: dict[str, Path], key: str, expected: str) -> None:
    detected = detect_file_type(samples[key], samples[key].name)
    assert detected.file_type == expected
    assert detected.mime_type


def test_uppercase_and_alternate_extensions(samples: dict[str, Path]) -> None:
    assert detect_file_type(samples["jpeg"], "SCAN.JPEG").file_type == "jpeg"
    assert detect_file_type(samples["tiff"], "scan.TIF").file_type == "tiff"


def test_missing_extension_uses_content(samples: dict[str, Path]) -> None:
    assert detect_file_type(samples["pdf"], "invoice").file_type == "pdf"


def test_extension_content_mismatch_is_rejected(samples: dict[str, Path]) -> None:
    with pytest.raises(FileTypeMismatchError, match="PNG"):
        detect_file_type(samples["png"], "invoice.pdf")
    with pytest.raises(FileTypeMismatchError):
        detect_file_type(samples["xlsx"], "invoice.csv")
    with pytest.raises(FileTypeMismatchError, match="plain text"):
        detect_file_type(samples["csv"], "invoice.pdf")


def test_unsupported_extension_is_rejected(samples: dict[str, Path]) -> None:
    with pytest.raises(UnsupportedFileTypeError, match=".docx"):
        detect_file_type(samples["pdf"], "letter.docx")


def test_text_without_csv_extension_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "notes"
    path.write_text("just some text", encoding="utf-8")
    with pytest.raises(UnsupportedFileTypeError, match="csv"):
        detect_file_type(path, "notes")


def test_unknown_binary_content(tmp_path: Path) -> None:
    path = tmp_path / "blob"
    path.write_bytes(bytes(range(256)) * 4)
    with pytest.raises(UnsupportedFileTypeError):
        detect_file_type(path, "blob")
    with pytest.raises(CorruptedFileError, match="not a valid PDF"):
        detect_file_type(path, "blob.pdf")


def test_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "empty.pdf"
    path.write_bytes(b"")
    with pytest.raises(EmptyDocumentError):
        detect_file_type(path, path.name)


def test_broken_zip_named_xlsx_is_corrupted(tmp_path: Path) -> None:
    path = tmp_path / "broken.xlsx"
    path.write_bytes(b"PK\x03\x04" + b"\x00garbage" * 50)
    with pytest.raises(CorruptedFileError):
        detect_file_type(path, path.name)


def test_non_excel_zip_is_not_xlsx(tmp_path: Path) -> None:
    path = tmp_path / "doc.xlsx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", "<w/>")
    with pytest.raises(CorruptedFileError, match="not a valid XLSX"):
        detect_file_type(path, path.name)


def test_password_protected_office_file(tmp_path: Path) -> None:
    # Encrypted OOXML is an OLE2 container with an "EncryptionInfo" stream entry.
    path = tmp_path / "locked.xlsx"
    path.write_bytes(OLE2_MAGIC + b"\x00" * 504 + "EncryptionInfo".encode("utf-16-le") + b"\x00" * 1024)
    with pytest.raises(EncryptedFileError):
        detect_file_type(path, path.name)
