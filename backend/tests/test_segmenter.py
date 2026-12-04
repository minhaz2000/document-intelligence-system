"""Invoice segmentation of multi-page / multi-invoice documents."""

from __future__ import annotations

from pathlib import Path

from app.extraction.segmenter import header_invoice_number, segment_pages
from app.ingestion import IngestionOptions, open_reader
from app.ingestion.base import PageResult
from tests.factories import make_text_pdf


def _page(number: int, text: str, method: str = "text", conf: float | None = None) -> PageResult:
    return PageResult(page_number=number, text=text, method=method, ocr_confidence=conf)


def _invoice(number: str) -> str:
    return f"ACME Ltd\nINVOICE\nInvoice No: {number}\nTotal: 10.00"


def test_header_number_requires_keyword_in_header() -> None:
    assert header_invoice_number(_invoice("INV-1")) == "INV-1"
    assert header_invoice_number("Terms and conditions\nPayment within 30 days") is None
    body = "\n".join(["line"] * 20) + "\nInvoice No: INV-9"  # below the header zone
    assert header_invoice_number(body) is None


def test_new_number_starts_new_segment_and_continuations_stay() -> None:
    pages = [
        _page(1, _invoice("INV-1")),
        _page(2, "Item list continued\nWidget 1 2.00 2.00"),  # no header: continuation
        _page(3, "INVOICE (page 2)\nInvoice No: inv 1"),  # same number, different formatting
        _page(4, _invoice("INV-2")),
        _page(5, _invoice("INV-3")),
    ]
    segments = list(segment_pages(pages))
    assert [(s.index, s.page_start, s.page_end) for s in segments] == [(0, 1, 3), (1, 4, 4), (2, 5, 5)]
    assert [s.invoice_number_hint for s in segments] == ["INV-1", "INV-2", "INV-3"]


def test_single_page_without_number_is_one_segment() -> None:
    segments = list(segment_pages([_page(1, "Some receipt text")]))
    assert len(segments) == 1 and segments[0].invoice_number_hint is None
    assert list(segment_pages([])) == []


def test_segment_is_yielded_before_later_pages_are_read() -> None:
    read: list[int] = []

    def stream() -> object:
        for number, text in enumerate([_invoice("A-1"), _invoice("A-2"), _invoice("A-3")], start=1):
            read.append(number)
            yield _page(number, text)

    first = next(segment_pages(stream()))  # type: ignore[arg-type]
    assert first.page_start == 1 and read == [1, 2]


def test_segment_ocr_confidence_is_lowest_ocr_page() -> None:
    segment = next(segment_pages([_page(1, _invoice("X-1"), "ocr", 0.9), _page(2, "more", "ocr", 0.7), _page(3, "text page")]))
    assert segment.ocr_confidence == 0.7
    assert next(segment_pages([_page(1, "digital")])).ocr_confidence is None


def test_multi_invoice_pdf_is_split(tmp_path: Path) -> None:
    pdf = make_text_pdf(
        tmp_path / "multi.pdf",
        pages=[_invoice("INV-100").splitlines(), ["Notes page for the same invoice"], _invoice("INV-101").splitlines()],
        with_table=False,
    )
    with open_reader(pdf, "pdf", IngestionOptions()) as reader:
        segments = list(segment_pages(reader.pages()))
    assert [(s.page_start, s.page_end, s.invoice_number_hint) for s in segments] == [(1, 2, "INV-100"), (3, 3, "INV-101")]
