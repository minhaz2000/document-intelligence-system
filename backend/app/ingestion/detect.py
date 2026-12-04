"""File-type detection from magic bytes, cross-checked against the file extension.

Supported types: pdf, jpeg, png, tiff, xlsx, xls, csv. CSV has no magic number, so it is accepted only
for a ``.csv`` name whose content looks like text.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path

from app.ingestion.errors import (
    CorruptedFileError,
    EmptyDocumentError,
    EncryptedFileError,
    FileTypeMismatchError,
    UnsupportedFileTypeError,
)

SNIFF_BYTES = 8192
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

MIME_TYPES = {
    "pdf": "application/pdf",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "tiff": "image/tiff",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xls": "application/vnd.ms-excel",
    "csv": "text/csv",
}

EXTENSIONS = {
    ".pdf": "pdf",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".png": "png",
    ".tif": "tiff",
    ".tiff": "tiff",
    ".xlsx": "xlsx",
    ".xls": "xls",
    ".csv": "csv",
}

IMAGE_TYPES = frozenset({"jpeg", "png", "tiff"})
SPREADSHEET_TYPES = frozenset({"xlsx", "xls", "csv"})


@dataclass(frozen=True)
class DetectedType:
    """Detected file type and its MIME type."""

    file_type: str
    mime_type: str


def _ole2_kind(path: Path) -> str:
    """Classify an OLE2 compound file. Encrypted OOXML (password-protected .xlsx) is stored as OLE2
    with an ``EncryptionInfo`` stream; a legacy workbook has a ``Workbook``/``Book`` stream."""
    with path.open("rb") as handle:
        data = handle.read(4 * 1024 * 1024)  # directory entries sit well within the first sectors
    if "EncryptionInfo".encode("utf-16-le") in data:
        return "encrypted"
    if "Workbook".encode("utf-16-le") in data or "Book".encode("utf-16-le") in data:
        return "xls"
    return "other"


def _zip_kind(path: Path) -> str:
    """Return ``xlsx`` for an Excel OOXML package, ``other`` for any other zip."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
    except zipfile.BadZipFile as exc:
        raise CorruptedFileError(f"File looks like a ZIP/XLSX package but cannot be opened: {exc}") from exc
    return "xlsx" if "xl/workbook.xml" in names else "other"


def _looks_like_text(head: bytes) -> bool:
    """Heuristic: no NUL bytes (UTF-16 with BOM is allowed) and mostly printable."""
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True
    if b"\x00" in head:
        return False
    control = sum(1 for b in head if b < 32 and b not in (9, 10, 13))
    return control <= len(head) * 0.01


def sniff_type(path: Path) -> str | None:
    """Detect the type from content alone. Returns None when no supported magic number matches."""
    with path.open("rb") as handle:
        head = handle.read(SNIFF_BYTES)
    if not head:
        raise EmptyDocumentError("File is empty")
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if head.startswith(b"PK\x03\x04"):
        kind = _zip_kind(path)
        return "xlsx" if kind == "xlsx" else None
    if head.startswith(OLE2_MAGIC):
        kind = _ole2_kind(path)
        if kind == "encrypted":
            raise EncryptedFileError("File is a password-protected Office document")
        return "xls" if kind == "xls" else None
    if _looks_like_text(head):
        return "text"
    return None


def detect_file_type(path: Path, filename: str) -> DetectedType:
    """Detect the type of ``path`` and check it against the extension of ``filename``.

    A missing extension is allowed for binary formats (the content decides). A present extension must
    agree with the content; otherwise ``FileTypeMismatchError`` is raised.
    """
    ext = Path(filename).suffix.lower()
    claimed = EXTENSIONS.get(ext)
    if ext and claimed is None:
        raise UnsupportedFileTypeError(f"Unsupported file extension '{ext}'. Supported: {', '.join(sorted(EXTENSIONS))}")

    sniffed = sniff_type(Path(path))
    if sniffed == "text":
        if claimed == "csv":
            return DetectedType("csv", MIME_TYPES["csv"])
        if claimed is None:
            raise UnsupportedFileTypeError("Plain-text files are accepted only with a .csv extension")
        raise FileTypeMismatchError(f"File has extension '{ext}' but contains plain text")
    if sniffed is None:
        if claimed is not None:
            raise CorruptedFileError(f"File has extension '{ext}' but its content is not a valid {claimed.upper()} file")
        raise UnsupportedFileTypeError("Unrecognised file content")
    if claimed is not None and claimed != sniffed:
        raise FileTypeMismatchError(f"File has extension '{ext}' but its content is {sniffed.upper()}")
    return DetectedType(sniffed, MIME_TYPES[sniffed])
