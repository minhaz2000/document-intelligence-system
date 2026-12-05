"""Opt-in smoke test against the real Gemini API: ``RUN_LIVE_LLM=1 pytest -m live``.

Skipped by default so the normal suite never needs network access, an API key or quota.
"""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from app.config import Settings
from app.extraction.llm_extractor import GeminiClient, LlmExtractor
from app.extraction.segmenter import Segment
from app.extraction.service import ExtractionService
from app.ingestion.base import PageResult
from app.search.embeddings import GeminiEmbedder

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("RUN_LIVE_LLM") != "1", reason="live LLM test: set RUN_LIVE_LLM=1 (needs GEMINI_API_KEY, LLM_MODEL and EMBEDDING_MODEL)"),
]

INVOICE_TEXT = """Acme Trading Ltd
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


@pytest.fixture(scope="module")
def live_settings() -> Settings:
    settings = Settings()
    if not settings.llm_enabled:
        pytest.skip("GEMINI_API_KEY and LLM_MODEL must be set in .env for the live test")
    return settings


def test_live_gemini_extraction_is_valid_json_and_grounded(live_settings: Settings) -> None:
    client = GeminiClient(live_settings.gemini_api_key or "", live_settings.llm_model or "", live_settings.llm_timeout_seconds)
    raw, parse_issues = LlmExtractor(client, max_retries=live_settings.llm_max_retries).extract(INVOICE_TEXT)
    assert parse_issues == []
    assert raw.invoice_number == "INV-2024-0042"
    assert raw.total == Decimal("247.50") and raw.currency == "USD"
    assert len(raw.line_items) == 2

    segment = Segment(index=0, pages=[PageResult(page_number=1, text=INVOICE_TEXT, method="text")])
    outcome = ExtractionService(live_settings, llm_client=client).extract_segment(segment)
    assert outcome.invoice.extraction_method == "llm", outcome.notes
    assert [issue for issue in outcome.issues if issue.code == "UNGROUNDED_VALUE"] == []
    assert outcome.invoice.invoice_date is not None and outcome.invoice.invoice_date.isoformat() == "2024-03-15"


def test_live_gemini_embeddings_rank_related_text_higher(live_settings: Settings) -> None:
    if not live_settings.embedding_model:
        pytest.skip("EMBEDDING_MODEL must be set in .env for the live embedding test")
    embedder = GeminiEmbedder(live_settings.embedding_model, live_settings.embedding_dim, api_key=live_settings.gemini_api_key)
    documents = embedder.embed([INVOICE_TEXT, "Quarterly cleaning services for office premises"], "document")
    query = embedder.embed(["fasteners and metal hardware"], "query")[0]
    assert documents.shape == (2, live_settings.embedding_dim)
    assert documents[0] @ query > documents[1] @ query
