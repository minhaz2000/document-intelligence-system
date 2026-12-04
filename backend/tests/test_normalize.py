"""Value normalisation: amounts, dates, currencies, text."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.extraction.normalize import (
    amounts_in_text,
    currencies_in_text,
    date_candidates,
    normalize_currency,
    normalize_supplier,
    normalize_text,
    parse_amount,
    parse_date,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,234.50", "1234.50"),
        ("1.234,50", "1234.50"),
        ("1,23,456.00", "123456.00"),  # Indian/Bangladeshi grouping
        ("BDT 8,050.00", "8050.00"),
        ("$99.99", "99.99"),
        ("1 200,00 €", "1200.00"),
        ("(100.00)", "-100.00"),
        ("-5", "-5"),
        ("1,5", "1.5"),
        ("1,500", "1500"),
        (12.5, "12.5"),
        (7, "7"),
    ],
)
def test_parse_amount(raw: object, expected: str) -> None:
    assert parse_amount(raw) == Decimal(expected)


@pytest.mark.parametrize("raw", [None, "", "abc", "N/A", "1.2.3,4,5", True])
def test_parse_amount_rejects_non_numbers(raw: object) -> None:
    assert parse_amount(raw) is None


def test_amounts_in_text_includes_every_reading() -> None:
    found = amounts_in_text("Total 1.234 and 2,500.75")
    assert {Decimal("1.234"), Decimal("1234"), Decimal("2500.75")} <= found


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-05", date(2026, 12, 5)),
        ("2026/12/05", date(2026, 12, 5)),
        ("05/12/2026", date(2026, 12, 5)),  # day-first by default
        ("12/25/2026", date(2026, 12, 25)),  # only month-first is valid
        ("5.12.26", date(2026, 12, 5)),
        ("5 Dec 2026", date(2026, 12, 5)),
        ("05-Dec-2026", date(2026, 12, 5)),
        ("December 5, 2026", date(2026, 12, 5)),
        ("5th December 2026", date(2026, 12, 5)),
    ],
)
def test_parse_date(raw: str, expected: date) -> None:
    assert parse_date(raw) == expected


@pytest.mark.parametrize("raw", ["", "soon", "32/13/2026", "2026-02-30", None])
def test_parse_date_rejects_invalid(raw: object) -> None:
    assert parse_date(raw) is None


def test_ambiguous_date_yields_both_readings() -> None:
    assert date_candidates("03/04/2026") == [date(2026, 4, 3), date(2026, 3, 4)]


@pytest.mark.parametrize(("raw", "expected"), [("usd", "USD"), ("৳", "BDT"), ("Tk", "BDT"), ("€", "EUR"), ("XYZ", None), ("", None)])
def test_normalize_currency(raw: str, expected: str | None) -> None:
    assert normalize_currency(raw) == expected


def test_currencies_in_text() -> None:
    assert currencies_in_text("Total: Tk 500 (approx. EUR 4)") == ["EUR", "BDT"]
    assert currencies_in_text("Invoice ABC 123") == []


def test_text_and_supplier_normalisation() -> None:
    assert normalize_text("  ACME   Trading, Ltd. ") == "acme trading ltd"
    assert normalize_supplier("Acme Trading Ltd.") == normalize_supplier("ACME TRADING LIMITED") == "acme trading"
    assert normalize_supplier(None) is None
