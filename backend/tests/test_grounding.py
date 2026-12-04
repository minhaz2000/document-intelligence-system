"""Grounding check: values not traceable to the source text are removed."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.extraction.grounding import ground_extraction
from app.schemas import InvoiceExtraction, LineItemData

SOURCE = """ACME TRADING LTD.
Invoice No: INV-2024-0042   Date: 15 Mar 2024
Customer: Globex Corporation
Steel bolts 10 12,50 125,00
Subtotal 1.225,00   VAT 122,50   Total EUR 1.347,50"""


def _extraction(**overrides: object) -> InvoiceExtraction:
    base: dict[str, object] = {
        "invoice_number": "INV-2024-0042",
        "invoice_date": date(2024, 3, 15),
        "supplier_name": "Acme Trading Ltd",
        "customer_name": "GLOBEX corporation",
        "subtotal": Decimal("1225.00"),
        "tax": Decimal("122.5"),
        "total": Decimal("1347.50"),
        "currency": "EUR",
        "line_items": [LineItemData(description="Steel bolts", quantity=Decimal("10"), unit_price=Decimal("12.50"), amount=Decimal("125.00"))],
        "field_confidence": {"total": 0.95},
        "extraction_method": "llm",
    }
    base.update(overrides)
    return InvoiceExtraction(**base)  # type: ignore[arg-type]


def test_grounded_values_survive_format_differences() -> None:
    result, issues = ground_extraction(_extraction(), SOURCE)
    assert issues == []
    assert result == _extraction()


def test_hallucinated_values_are_removed_with_issue() -> None:
    hallucinated = _extraction(
        total=Decimal("9999.00"),
        invoice_date=date(2024, 3, 16),
        customer_name="Initech",
        currency="USD",
        line_items=[LineItemData(description="Steel bolts", quantity=Decimal("11"), amount=Decimal("125.00")), LineItemData(description="Ghost item")],
    )
    result, issues = ground_extraction(hallucinated, SOURCE)
    assert result.total is None and result.field_confidence["total"] == 0.0
    assert result.invoice_date is None and result.customer_name is None and result.currency is None
    assert result.invoice_number == "INV-2024-0042"  # grounded values untouched
    assert len(result.line_items) == 1 and result.line_items[0].quantity is None and result.line_items[0].amount == Decimal("125.00")
    assert {issue.field for issue in issues} == {
        "total", "invoice_date", "customer_name", "currency", "line_items[0].quantity", "line_items[1].description",
    }
    assert all(issue.code == "UNGROUNDED_VALUE" for issue in issues)
    total_issue = next(issue for issue in issues if issue.field == "total")
    assert total_issue.actual == "9999.00"


def test_partial_word_is_not_grounded() -> None:
    _, issues = ground_extraction(_extraction(supplier_name="Acme Trad"), SOURCE)
    assert [issue.field for issue in issues] == ["supplier_name"]


def test_input_is_not_mutated() -> None:
    original = _extraction(total=Decimal("1"))
    ground_extraction(original, SOURCE)
    assert original.total == Decimal("1")
