"""Every single-invoice validation rule, and the needs_review decision."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.schemas import InvoiceExtraction, IssueData, LineItemData
from app.validation.rules import ValidationConfig, needs_review, validate_invoice

TODAY = date(2026, 12, 5)
CONFIG = ValidationConfig()


def _valid(**overrides: object) -> InvoiceExtraction:
    data: dict[str, object] = {
        "invoice_number": "INV-1",
        "invoice_date": date(2026, 11, 1),
        "supplier_name": "Acme Trading Ltd",
        "customer_name": "Globex",
        "subtotal": Decimal("225.00"),
        "tax": Decimal("22.50"),
        "total": Decimal("247.50"),
        "currency": "USD",
        "line_items": [
            LineItemData(description="Bolts", quantity=Decimal("10"), unit_price=Decimal("12.50"), amount=Decimal("125.00")),
            LineItemData(description="Wire", quantity=Decimal("5"), unit_price=Decimal("20.00"), amount=Decimal("100.00")),
        ],
        "field_confidence": {"invoice_number": 0.9, "total": 0.9},
    }
    data.update(overrides)
    return InvoiceExtraction(**data)


def _codes(invoice: InvoiceExtraction, **kwargs: object) -> list[str]:
    return [issue.code for issue in validate_invoice(invoice, CONFIG, TODAY, **kwargs)]  # type: ignore[arg-type]


def test_valid_invoice_has_no_issues() -> None:
    issues = validate_invoice(_valid(), CONFIG, TODAY)
    assert issues == []
    assert not needs_review(issues)


def test_missing_required_fields() -> None:
    issues = validate_invoice(_valid(invoice_number=None, supplier_name=None, invoice_date=None, total=None), CONFIG, TODAY)
    missing = {issue.field for issue in issues if issue.code == "MISSING_FIELD"}
    assert missing == {"invoice_number", "supplier_name", "invoice_date", "total"}
    assert all(issue.severity == "error" for issue in issues if issue.code == "MISSING_FIELD")
    assert needs_review(issues)


def test_optional_fields_may_be_missing() -> None:
    assert _codes(_valid(customer_name=None, currency=None)) == []


def test_negative_total_is_invalid_number() -> None:
    issues = validate_invoice(_valid(total=Decimal("-247.50")), CONFIG, TODAY)
    invalid = [issue for issue in issues if issue.code == "INVALID_NUMBER"]
    assert invalid[0].field == "total" and invalid[0].actual == "-247.50"


def test_absurd_magnitude_is_invalid_number() -> None:
    assert "INVALID_NUMBER" in _codes(_valid(total=Decimal("5e15")))


def test_negative_line_amount_allowed_for_discounts() -> None:
    items = [
        LineItemData(description="Item", quantity=Decimal("1"), unit_price=Decimal("100"), amount=Decimal("100")),
        LineItemData(description="Discount", quantity=Decimal("1"), unit_price=Decimal("-10"), amount=Decimal("-10")),
    ]
    assert _codes(_valid(line_items=items, subtotal=Decimal("90"), tax=Decimal("0"), total=Decimal("90"))) == []


def test_negative_quantity_is_invalid() -> None:
    items = [LineItemData(description="X", quantity=Decimal("-1"), unit_price=Decimal("5"), amount=Decimal("-5"))]
    issues = validate_invoice(_valid(line_items=items, subtotal=Decimal("-5"), tax=Decimal("0"), total=Decimal("0")), CONFIG, TODAY)
    assert any(issue.code == "INVALID_NUMBER" and issue.field == "line_items[0].quantity" for issue in issues)


def test_future_date_is_invalid() -> None:
    issues = validate_invoice(_valid(invoice_date=date(2027, 1, 10)), CONFIG, TODAY)
    assert [issue.code for issue in issues] == ["INVALID_DATE"]
    assert issues[0].actual == "2027-01-10"


def test_tomorrow_is_within_timezone_grace() -> None:
    assert _codes(_valid(invoice_date=date(2026, 12, 6))) == []


def test_line_item_mismatch() -> None:
    items = [LineItemData(description="Bolts", quantity=Decimal("10"), unit_price=Decimal("12.50"), amount=Decimal("130.00"))]
    issues = validate_invoice(_valid(line_items=items, subtotal=Decimal("130.00"), total=Decimal("152.50")), CONFIG, TODAY)
    assert [issue.code for issue in issues] == ["LINE_ITEM_MISMATCH"]
    assert issues[0].expected == "125.00" and issues[0].actual == "130.00"


def test_line_item_rounding_within_tolerance() -> None:
    items = [LineItemData(description="Rounded", quantity=Decimal("3"), unit_price=Decimal("3.333"), amount=Decimal("10.00"))]
    assert _codes(_valid(line_items=items, subtotal=Decimal("10.00"), tax=Decimal("0"), total=Decimal("10.00"))) == []


def test_subtotal_mismatch() -> None:
    issues = validate_invoice(_valid(subtotal=Decimal("230.00"), total=Decimal("252.50")), CONFIG, TODAY)
    assert [issue.code for issue in issues] == ["SUBTOTAL_MISMATCH"]
    assert issues[0].expected == "225.00"


def test_subtotal_check_skipped_when_a_line_amount_is_missing() -> None:
    items = [LineItemData(description="A", amount=Decimal("125.00")), LineItemData(description="B")]
    assert "SUBTOTAL_MISMATCH" not in _codes(_valid(line_items=items))


def test_total_mismatch() -> None:
    issues = validate_invoice(_valid(total=Decimal("250.00")), CONFIG, TODAY)
    assert [issue.code for issue in issues] == ["TOTAL_MISMATCH"]
    assert issues[0].expected == "247.50" and issues[0].actual == "250.00"


def test_total_within_tolerance_passes() -> None:
    assert _codes(_valid(total=Decimal("247.51"))) == []


def test_tolerance_is_configurable() -> None:
    strict = ValidationConfig(tolerance=Decimal("0"))
    codes = [issue.code for issue in validate_invoice(_valid(total=Decimal("247.51")), strict, TODAY)]
    assert codes == ["TOTAL_MISMATCH"]


def test_total_check_needs_tax() -> None:
    assert "TOTAL_MISMATCH" not in _codes(_valid(tax=None, total=Decimal("999")))


def test_low_field_confidence_on_required_field_needs_review() -> None:
    issues = validate_invoice(_valid(field_confidence={"total": 0.3}), CONFIG, TODAY)
    assert [(issue.code, issue.severity, issue.field) for issue in issues] == [("LOW_CONFIDENCE", "warning", "total")]
    assert needs_review(issues)


def test_low_confidence_on_optional_field_does_not_need_review() -> None:
    issues = validate_invoice(_valid(field_confidence={"customer_name": 0.3}), CONFIG, TODAY)
    assert [issue.field for issue in issues] == ["customer_name"]
    assert not needs_review(issues)


def test_low_ocr_confidence_is_reported() -> None:
    issues = validate_invoice(_valid(), CONFIG, TODAY, ocr_confidence=0.4)
    assert [(issue.code, issue.field) for issue in issues] == [("LOW_CONFIDENCE", None)]


def test_manual_values_are_trusted() -> None:
    invoice = _valid(field_confidence={"total": 0.1}, field_source={"total": "manual"})
    assert _codes(invoice) == []


def test_warning_alone_does_not_need_review() -> None:
    issues = validate_invoice(_valid(), CONFIG, TODAY)
    issues.append(IssueData(code="UNGROUNDED_VALUE", severity="warning", field="customer_name", message="x"))
    assert not needs_review(issues)
