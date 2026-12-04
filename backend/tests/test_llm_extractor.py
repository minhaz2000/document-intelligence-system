"""LLM extractor and extraction service with a mocked model client (no network)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.config import Settings
from app.extraction.llm_extractor import LlmError, LlmExtractor, chunk_text, merge_extractions, parse_llm_payload
from app.extraction.prompts import RESPONSE_SCHEMA, SYSTEM_PROMPT
from app.extraction.segmenter import Segment
from app.extraction.service import ExtractionService, cross_check
from app.ingestion.base import PageResult
from app.schemas import InvoiceExtraction

SOURCE = """Acme Trading Ltd
INVOICE
Invoice No: INV-2024-0042
Invoice Date: 15/03/2024
Customer: Globex Corporation
Description Qty Unit Price Amount
Steel bolts 10 12.50 125.00
Copper wire 5 20.00 100.00
Subtotal: 225.00
Tax: 22.50
Total: 247.50 USD"""

GOOD_RESPONSE: dict[str, Any] = {
    "invoice_number": "INV-2024-0042",
    "invoice_date": "2024-03-15",
    "supplier_name": "Acme Trading Ltd",
    "customer_name": "Globex Corporation",
    "subtotal": "225.00",
    "tax": "22.50",
    "total": "247.50",
    "currency": "USD",
    "line_items": [
        {"description": "Steel bolts", "quantity": "10", "unit_price": "12.50", "amount": "125.00"},
        {"description": "Copper wire", "quantity": "5", "unit_price": "20.00", "amount": "100.00"},
    ],
    "confidence": {"invoice_number": 0.99, "total": 0.97, "supplier_name": 0.9},
}


class FakeClient:
    """Returns queued responses (dicts are JSON-encoded, exceptions are raised) and records every call."""

    model = "fake-model"

    def __init__(self, *responses: object) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def generate_json(self, system: str, prompt: str, schema: dict[str, Any]) -> str:
        self.calls.append((system, prompt, schema))
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(response, Exception):
            raise response
        return response if isinstance(response, str) else json.dumps(response)


class StatusError(Exception):
    """Mimics google.genai.errors.APIError, which carries the HTTP status in ``code``."""

    def __init__(self, code: int) -> None:
        super().__init__(f"HTTP {code}")
        self.code = code


def _segment(text: str = SOURCE, method: str = "text", conf: float | None = None) -> Segment:
    return Segment(index=0, pages=[PageResult(page_number=1, text=text, method=method, ocr_confidence=conf)])


def _service(client: FakeClient, sleeps: list[float] | None = None) -> ExtractionService:
    settings = Settings(_env_file=None, gemini_api_key=None, llm_model=None, llm_max_retries=3, llm_retry_base_seconds=1.0)
    return ExtractionService(settings, llm_client=client, sleep=(sleeps.append if sleeps is not None else lambda _: None))


def test_llm_call_uses_prompt_schema_and_normalises_output() -> None:
    client = FakeClient(GOOD_RESPONSE)
    outcome = _service(client).extract_segment(_segment())
    system, prompt, schema = client.calls[0]
    assert system == SYSTEM_PROMPT and schema == RESPONSE_SCHEMA and SOURCE in prompt
    assert "use null when a value is not present" in SYSTEM_PROMPT.lower() and "never guess" in SYSTEM_PROMPT.lower()
    invoice = outcome.invoice
    assert invoice.extraction_method == "llm"
    assert invoice.invoice_date == date(2024, 3, 15) and invoice.total == Decimal("247.50") and invoice.currency == "USD"
    assert len(invoice.line_items) == 2 and invoice.line_items[1].amount == Decimal("100.00")
    assert invoice.field_confidence["invoice_number"] == 0.99
    assert invoice.field_source["total"] == "llm"
    assert outcome.issues == []


def test_hallucinated_value_is_removed_by_grounding() -> None:
    hallucinated = {**GOOD_RESPONSE, "total": "250.00", "customer_name": "Initech LLC", "line_items": GOOD_RESPONSE["line_items"] + [{"description": "Delivery fee", "quantity": None, "unit_price": None, "amount": "2.50"}]}
    outcome = _service(FakeClient(hallucinated)).extract_segment(_segment())
    codes = {(issue.code, issue.field) for issue in outcome.issues}
    assert ("UNGROUNDED_VALUE", "total") in codes and ("UNGROUNDED_VALUE", "customer_name") in codes
    assert ("UNGROUNDED_VALUE", "line_items[2].description") in codes
    # rules cross-check refills the fields from text that is actually there
    assert outcome.invoice.total == Decimal("247.50") and outcome.invoice.field_source["total"] == "rules"
    assert outcome.invoice.customer_name == "Globex Corporation"
    assert all(item.description != "Delivery fee" for item in outcome.invoice.line_items)


def test_hallucinated_value_without_rule_support_ends_null() -> None:
    text = "Acme Trading Ltd\nInvoice No: Q-7\nTotal: 50.00"
    response = {"invoice_number": "Q-7", "invoice_date": "2024-01-01", "supplier_name": None, "customer_name": None,
                "subtotal": "45.00", "tax": "5.00", "total": "50.00", "currency": "USD", "line_items": [], "confidence": {}}
    outcome = _service(FakeClient(response)).extract_segment(_segment(text))
    invoice = outcome.invoice
    assert invoice.invoice_date is None and invoice.subtotal is None and invoice.tax is None and invoice.currency is None
    assert invoice.field_confidence["subtotal"] == 0.0
    assert invoice.total == Decimal("50.00")


def test_transient_errors_are_retried_with_exponential_backoff() -> None:
    sleeps: list[float] = []
    client = FakeClient(StatusError(429), StatusError(503), GOOD_RESPONSE)
    outcome = _service(client, sleeps).extract_segment(_segment())
    assert len(client.calls) == 3 and sleeps == [1.0, 2.0]
    assert outcome.invoice.extraction_method == "llm"


def test_invalid_json_is_retried() -> None:
    client = FakeClient("not json", GOOD_RESPONSE)
    assert _service(client).extract_segment(_segment()).invoice.extraction_method == "llm"
    assert len(client.calls) == 2


def test_falls_back_to_rules_after_max_retries() -> None:
    sleeps: list[float] = []
    client = FakeClient(TimeoutError("read timed out"))
    outcome = _service(client, sleeps).extract_segment(_segment())
    assert len(client.calls) == 3 and sleeps == [1.0, 2.0]
    assert outcome.invoice.extraction_method == "rules"
    assert outcome.invoice.total == Decimal("247.50")
    assert "fell back to rules" in outcome.notes[0]


def test_permission_error_is_not_retried() -> None:
    client = FakeClient(StatusError(403))
    outcome = _service(client).extract_segment(_segment())
    assert len(client.calls) == 1 and outcome.invoice.extraction_method == "rules"


def test_disagreement_with_rules_lowers_confidence() -> None:
    llm = InvoiceExtraction(invoice_number="INV-1", total=Decimal("10"), field_confidence={"invoice_number": 0.9, "total": 0.9}, extraction_method="llm")
    rules = InvoiceExtraction(invoice_number="inv-1", total=Decimal("12"), field_confidence={"invoice_number": 0.8, "total": 0.8}, extraction_method="rules")
    merged = cross_check(llm, rules)
    assert merged.field_confidence["invoice_number"] == 0.9  # same after normalisation
    assert merged.field_confidence["total"] == pytest.approx(0.63)
    assert merged.total == Decimal("10")


def test_unparseable_llm_values_are_dropped_with_issue() -> None:
    extraction, issues = parse_llm_payload({"total": "about fifty", "invoice_date": "someday", "currency": "dollars?"}, None)
    assert extraction.total is None and extraction.invoice_date is None and extraction.currency is None
    assert {(i.code, i.field) for i in issues} == {("INVALID_NUMBER", "total"), ("INVALID_DATE", "invoice_date")}


def test_ocr_confidence_scales_llm_confidence() -> None:
    extraction, _ = parse_llm_payload({"total": "5.00", "confidence": {"total": 0.9}}, ocr_confidence=0.5)
    assert extraction.field_confidence["total"] == 0.45


def test_long_text_is_chunked_and_merged() -> None:
    header = "Acme Trading Ltd\nInvoice No: INV-9\n"
    body = "".join(f"Item {n} 1 1.00 1.00\n" for n in range(400))
    text = header + body + "Total: 400.00"
    first = {"invoice_number": "INV-9", "supplier_name": "Acme Trading Ltd", "total": None, "line_items": [{"description": "Item 0", "quantity": "1", "unit_price": "1.00", "amount": "1.00"}], "confidence": {"invoice_number": 0.9}}
    last = {"invoice_number": None, "total": "400.00", "line_items": [{"description": "Item 399", "quantity": "1", "unit_price": "1.00", "amount": "1.00"}], "confidence": {"total": 0.9}}
    client = FakeClient(first, last)
    settings = Settings(_env_file=None, llm_max_chunk_chars=5000)
    service = ExtractionService(settings, llm_client=client, sleep=lambda _: None)
    outcome = service.extract_segment(_segment(text))
    assert len(client.calls) == 2  # ~8.4k chars / 5k budget
    assert "part 1 of 2" in client.calls[0][1] and "part 2 of 2" in client.calls[1][1]
    invoice = outcome.invoice
    assert invoice.invoice_number == "INV-9" and invoice.total == Decimal("400.00")
    assert [item.description for item in invoice.line_items] == ["Item 0", "Item 399"]


def test_chunk_text_respects_budget() -> None:
    text = "".join(f"line {n}\n" for n in range(1000)) + "x" * 2500
    chunks = chunk_text(text, 1000)
    assert all(len(chunk) <= 1000 for chunk in chunks)
    assert "".join(chunks) == text
    assert chunk_text("short", 1000) == ["short"]


def test_merge_prefers_more_confident_value() -> None:
    a = InvoiceExtraction(invoice_number="A", field_confidence={"invoice_number": 0.5}, extraction_method="llm")
    b = InvoiceExtraction(invoice_number="B", field_confidence={"invoice_number": 0.9}, extraction_method="llm")
    assert merge_extractions([a, b]).invoice_number == "B"


def test_no_client_means_rules_mode() -> None:
    service = ExtractionService(Settings(_env_file=None, gemini_api_key=None))
    assert service.llm is None and service.model_name is None
    assert service.extract_segment(_segment()).invoice.extraction_method == "rules"


def test_llm_error_message_is_readable() -> None:
    extractor = LlmExtractor(FakeClient(StatusError(401)), sleep=lambda _: None)
    with pytest.raises(LlmError, match="StatusError: HTTP 401"):
        extractor.extract(SOURCE)
