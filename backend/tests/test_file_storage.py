"""Upload storage: sanitized names, UUID paths, SHA-256, size limits, traversal protection."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest

from app.storage.files import EmptyFileError, FileTooLargeError, LocalFileStorage, sanitize_filename


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("invoice.pdf", "invoice.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Windows\\evil.exe", "evil.exe"),
        ("my invoice (1).PDF", "my_invoice_1.PDF"),
        ("Fäktura№5.pdf", "FakturaNo5.pdf"),
        ("инвойс.pdf", "file.pdf"),
        ("CON.txt", "_CON.txt"),
        ("", "file"),
        ("....", "file"),
    ],
)
def test_sanitize_filename(raw: str, expected: str) -> None:
    assert sanitize_filename(raw) == expected


def test_sanitize_filename_truncates_long_names() -> None:
    name = sanitize_filename("a" * 500 + ".xlsx")
    assert len(name) <= 120 and name.endswith(".xlsx")


def test_save_computes_sha_and_uses_uuid_folder(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    data = b"%PDF-1.7 hello"
    first = storage.save(io.BytesIO(data), "../inv.pdf", max_bytes=1024)
    second = storage.save(io.BytesIO(data), "inv.pdf", max_bytes=1024)

    assert first.sha256 == hashlib.sha256(data).hexdigest() == second.sha256
    assert first.size_bytes == len(data)
    assert first.filename == "inv.pdf"
    assert first.key != second.key  # same name never collides
    assert storage.path(first.key).read_bytes() == data
    assert storage.path(first.key).is_relative_to(tmp_path.resolve())


def test_save_rejects_too_large_and_leaves_nothing(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    with pytest.raises(FileTooLargeError):
        storage.save(io.BytesIO(b"x" * 2048), "big.csv", max_bytes=1024)
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


def test_save_rejects_empty(tmp_path: Path) -> None:
    with pytest.raises(EmptyFileError):
        LocalFileStorage(tmp_path).save(io.BytesIO(b""), "empty.pdf", max_bytes=1024)


def test_path_blocks_traversal(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        LocalFileStorage(tmp_path / "store").path("../outside.txt")


def test_delete_removes_file(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    stored = storage.save(io.BytesIO(b"abc"), "a.csv", max_bytes=1024)
    storage.delete(stored.key)
    assert not storage.path(stored.key).exists()
