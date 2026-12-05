"""Cross-verification: invoice matching by number and field-level differences."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.models import Document, Invoice, LineItem
from app.schemas import InvoiceExtraction, LineItemData
from app.validation.crossverify import IdentifiedInvoice, cross_verify, cross_verify_documents, match_key

TOL = Decimal("0.01")


def _inv(number: str | None, total: str = "100.00", **kwargs: object) -> IdentifiedInvoice:
    data = InvoiceExtraction(invoice_number=number, supplier_name="Acme Ltd", invoice_date=date(2026, 1, 5), total=Decimal(total), **kwargs)
    return IdentifiedInvoice(invoice_id=f"id-{number}-{total}", data=data)


def test_match_key_ignores_case_and_punctuation() -> None:
    assert match_key("inv-2024/0042") == match_key("INV 20240042") == "INV20240042"
    assert match_key("--") is None


def test_identical_documents_are_consistent() -> None:
    result = cross_verify("a", [_inv("INV-1"), _inv("INV-2")], "b", [_inv("inv 2"), _inv("INV1")], TOL)
    assert result.consistent
    assert [m.invoice_number for m in result.matched] == ["INV-1", "INV-2"]
    assert not result.only_in_a and not result.only_in_b


def test_field_differences_reported() -> None:
    a = _inv("INV-1", total="100.00", currency="USD")
    b = _inv("INV-1", total="110.00", currency="EUR")
    result = cross_verify("a", [a], "b", [b], TOL)
    assert not result.consistent
    diffs = {d.field: (d.value_a, d.value_b) for d in result.matched[0].differences}
    assert diffs == {"total": ("100.00", "110.00"), "currency": ("USD", "EUR")}


def test_amounts_within_tolerance_and_text_case_are_equal() -> None:
    a = _inv("INV-1", total="100.00", customer_name="Globex Corp")
    b = _inv("INV-1", total="100.004", customer_name="GLOBEX  corp")
    assert cross_verify("a", [a], "b", [b], TOL).consistent


def test_null_versus_value_is_a_difference() -> None:
    a = _inv("INV-1", tax=Decimal("5"))
    b = _inv("INV-1")
    diffs = cross_verify("a", [a], "b", [b], TOL).matched[0].differences
    assert [(d.field, d.value_a, d.value_b) for d in diffs] == [("tax", "5", None)]


def test_line_items_compared_by_count_and_sum() -> None:
    items = [LineItemData(description="x", amount=Decimal("60")), LineItemData(description="y", amount=Decimal("40"))]
    a = _inv("INV-1", line_items=items)
    b = _inv("INV-1", line_items=[LineItemData(description="x and y", amount=Decimal("90"))])
    diffs = {d.field: (d.value_a, d.value_b) for d in cross_verify("a", [a], "b", [b], TOL).matched[0].differences}
    assert diffs == {"line_items.count": ("2", "1"), "line_items.sum_amount": ("100", "90")}


def test_unmatched_invoices_listed_on_both_sides() -> None:
    result = cross_verify("a", [_inv("INV-1"), _inv(None)], "b", [_inv("INV-2")], TOL)
    assert not result.consistent and not result.matched
    assert {u.invoice_number for u in result.only_in_a} == {"INV-1", None}
    assert [u.invoice_number for u in result.only_in_b] == ["INV-2"]


def test_repeated_numbers_paired_in_order() -> None:
    result = cross_verify("a", [_inv("INV-1", "10"), _inv("INV-1", "20")], "b", [_inv("INV-1", "10")], TOL)
    assert len(result.matched) == 1 and result.matched[0].consistent
    assert [u.total for u in result.only_in_a] == [Decimal("20")]


def test_cross_verify_documents_from_database(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        docs = []
        for name, total in (("a.pdf", "100.00"), ("b.xlsx", "105.00")):
            doc = Document(original_filename=name, stored_path=name, size_bytes=1, sha256=name * 8)
            doc.invoices = [Invoice(invoice_number="INV-9", supplier_name="Acme", total=Decimal(total), line_items=[LineItem(position=0, description="x", amount=Decimal(total))])]
            session.add(doc)
            docs.append(doc)
        session.commit()
        result = cross_verify_documents(session, docs[0].id, docs[1].id, TOL)
        assert {d.field for d in result.matched[0].differences} == {"total", "line_items.sum_amount"}
        with pytest.raises(LookupError):
            cross_verify_documents(session, docs[0].id, "missing", TOL)
