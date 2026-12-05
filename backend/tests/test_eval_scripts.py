"""Dataset generator and evaluation helpers (scripts/): ground truth must agree with the validation rules."""

from __future__ import annotations

import importlib.util
import random
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest

from app.schemas import InvoiceExtraction, LineItemData
from app.validation.rules import ValidationConfig, validate_invoice

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gen() -> ModuleType:
    return _load("generate_dataset")


@pytest.fixture(scope="module")
def ev() -> ModuleType:
    return _load("evaluate")


@pytest.mark.parametrize("error", [None, "total_mismatch", "subtotal_mismatch", "line_item_mismatch", "missing_supplier_name", "missing_invoice_date", "missing_total", "future_date"])
def test_expected_issues_match_validation_rules(gen: ModuleType, error: str | None) -> None:
    rng = random.Random(1)
    for index in range(20):
        inv = gen.make_invoice(rng, index, "ABC"[index % 3], index)
        if error:
            gen.plant(inv, error, rng)
        extraction = InvoiceExtraction(
            invoice_number=inv.invoice_number, invoice_date=inv.invoice_date, supplier_name=inv.supplier_name, customer_name=inv.customer_name,
            subtotal=inv.subtotal, tax=inv.tax, total=inv.total, currency=inv.currency,
            line_items=[LineItemData(description=i.description, quantity=i.quantity, unit_price=i.unit_price, amount=i.amount) for i in inv.items],
        )
        actual = {(i.code, i.field) for i in validate_invoice(extraction, ValidationConfig(), date(2026, 12, 5))}
        assert actual == {(i["code"], i["field"]) for i in gen.expected_issues(inv)}


def test_carrier_counts_add_up(gen: ModuleType) -> None:
    for n in (20, 60, 100):
        counts = gen.carrier_counts(n)
        assert sum(counts.values()) == n and min(counts.values()) >= 1


def test_field_equal_normalises(ev: ModuleType) -> None:
    assert ev.field_equal("supplier_name", "Acme Ltd.", "acme  ltd")
    assert ev.field_equal("total", "100.00", "100.009")
    assert not ev.field_equal("total", "100.00", "100.02")
    assert ev.field_equal("customer_name", None, None)
    assert not ev.field_equal("customer_name", None, "Someone")  # a value the document does not print
    assert not ev.field_equal("invoice_date", "2026-01-02", None)


def test_match_invoices_by_number_then_order(ev: ModuleType) -> None:
    truth = [{"invoice_number": "INV-1"}, {"invoice_number": "INV-2"}, {"invoice_number": None}]
    predicted = [{"invoice_number": "inv 2"}, {"invoice_number": "X"}, {"invoice_number": "INV1"}, {"invoice_number": "extra"}]
    matched, extra = ev.match_invoices(truth, predicted)
    assert [p["invoice_number"] for _, p in matched] == ["INV1", "inv 2", "X"]
    assert extra == [{"invoice_number": "extra"}]
