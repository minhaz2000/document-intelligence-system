"""File storage for uploads: generated UUID paths, sanitized names, streaming SHA-256 and size limit."""

from __future__ import annotations

import hashlib
import re
import shutil
import unicodedata
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

CHUNK_SIZE = 1024 * 1024
_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class FileTooLargeError(ValueError):
    """Raised when an upload exceeds the configured size limit."""


class EmptyFileError(ValueError):
    """Raised when an upload contains zero bytes."""


@dataclass(frozen=True)
class StoredFile:
    """Result of saving an upload."""

    key: str  # storage-relative path, e.g. "ab/ab12.../invoice.pdf"
    filename: str  # sanitized original name
    size_bytes: int
    sha256: str


def sanitize_filename(name: str, max_length: int = 120) -> str:
    """Strip directories, normalise to ASCII and replace unsafe characters. Never returns an empty name."""
    def clean(part: str) -> str:
        ascii_part = unicodedata.normalize("NFKD", part).encode("ascii", "ignore").decode("ascii")
        return _UNSAFE_CHARS.sub("_", ascii_part).strip("._ ")

    base = re.split(r"[\\/]", name or "")[-1]
    stem, dot, ext = base.rpartition(".")
    if not dot:
        stem, ext = base, ""
    stem, ext = clean(stem), clean(ext)[:10]
    if not stem and not ext:
        return "file"
    if not stem:
        stem = "file"
    if stem.upper() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    stem = stem[: max(1, max_length - len(ext) - 1)]
    return f"{stem}.{ext}" if ext else stem


class FileStorage(ABC):
    """Interface for storing uploaded files."""

    @abstractmethod
    def save(self, stream: BinaryIO, filename: str, max_bytes: int) -> StoredFile:
        """Persist ``stream``; raise ``FileTooLargeError`` / ``EmptyFileError`` and store nothing on failure."""

    @abstractmethod
    def path(self, key: str) -> Path:
        """Local filesystem path for a stored key."""

    @abstractmethod
    def delete(self, key: str) -> None:
        """Remove a stored file (no error if missing)."""


class LocalFileStorage(FileStorage):
    """Stores files under ``root/<2-char prefix>/<uuid>/<sanitized name>``."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, stream: BinaryIO, filename: str, max_bytes: int) -> StoredFile:
        """Stream to disk while hashing; enforce ``max_bytes``."""
        safe_name = sanitize_filename(filename)
        file_id = uuid.uuid4().hex
        folder = self.root / file_id[:2] / file_id
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / safe_name
        digest = hashlib.sha256()
        size = 0
        try:
            with target.open("wb") as out:
                while chunk := stream.read(CHUNK_SIZE):
                    size += len(chunk)
                    if size > max_bytes:
                        raise FileTooLargeError(f"File exceeds the maximum size of {max_bytes // (1024 * 1024)} MB")
                    digest.update(chunk)
                    out.write(chunk)
            if size == 0:
                raise EmptyFileError("File is empty")
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        key = target.relative_to(self.root).as_posix()
        return StoredFile(key=key, filename=safe_name, size_bytes=size, sha256=digest.hexdigest())

    def path(self, key: str) -> Path:
        """Resolve ``key`` inside the storage root, rejecting path traversal."""
        resolved = (self.root / key).resolve()
        if not resolved.is_relative_to(self.root):
            raise ValueError("Invalid storage key")
        return resolved

    def delete(self, key: str) -> None:
        """Delete the file and its UUID folder."""
        shutil.rmtree(self.path(key).parent, ignore_errors=True)
