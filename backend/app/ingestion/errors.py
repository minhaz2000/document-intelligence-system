"""Ingestion error hierarchy.

Every ``IngestionError`` is a permanent problem with the file itself (wrong type, corrupted, encrypted,
empty, ...). The worker marks the document FAILED with ``str(error)`` and does not retry.
"""

from __future__ import annotations


class IngestionError(Exception):
    """Base class for file problems that make a document unprocessable. ``code`` is machine-readable."""

    code = "INGESTION_ERROR"


class UnsupportedFileTypeError(IngestionError):
    """The content is not one of the supported formats."""

    code = "UNSUPPORTED_FILE_TYPE"


class FileTypeMismatchError(IngestionError):
    """The file extension does not match the content's magic bytes."""

    code = "FILE_TYPE_MISMATCH"


class CorruptedFileError(IngestionError):
    """The file claims a supported format but cannot be parsed."""

    code = "CORRUPTED_FILE"


class EncryptedFileError(IngestionError):
    """The file is password protected."""

    code = "ENCRYPTED_FILE"


class EmptyDocumentError(IngestionError):
    """The file parses but contains no pages, frames or cells."""

    code = "EMPTY_DOCUMENT"


class OcrUnavailableError(IngestionError):
    """OCR is required (image input) but Tesseract is not installed or configured."""

    code = "OCR_UNAVAILABLE"
