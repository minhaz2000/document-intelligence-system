"""LLM invoice extraction with Google Gemini: JSON-schema constrained, temperature 0, retried with backoff.

The model client sits behind the small ``LlmClient`` protocol so tests can substitute a fake. Output
is parsed into ``InvoiceExtraction`` here; the grounding check is applied by the caller.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Protocol

from app.extraction.normalize import clean_string, normalize_currency, parse_amount, parse_date
from app.extraction.prompts import RESPONSE_SCHEMA, SYSTEM_PROMPT, build_user_prompt
from app.schemas import INVOICE_SCALAR_FIELDS, MONEY_FIELDS, InvoiceExtraction, IssueData, LineItemData

logger = logging.getLogger(__name__)

DEFAULT_FIELD_CONFIDENCE = 0.8  # used when the model returns a value without a confidence
_NON_RETRYABLE_STATUS = frozenset({400, 401, 403, 404})


class LlmError(Exception):
    """The LLM call failed after all retries (or failed permanently); callers fall back to rules."""


class LlmClient(Protocol):
    """Minimal interface of a JSON-producing model."""

    model: str

    def generate_json(self, system: str, prompt: str, schema: dict[str, Any]) -> str:
        """Return the model's raw JSON text for ``prompt``."""
        ...


class GeminiClient:
    """``LlmClient`` backed by the google-genai SDK."""

    def __init__(self, api_key: str, model: str, timeout_seconds: float = 60.0) -> None:
        from google import genai  # imported lazily: only the worker needs the SDK
        from google.genai import types

        self.model = model
        self._types = types
        self._client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=int(timeout_seconds * 1000)))

    def generate_json(self, system: str, prompt: str, schema: dict[str, Any]) -> str:
        """One ``generate_content`` call with temperature 0 and a JSON response schema."""
        response = self._client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=self._types.GenerateContentConfig(
                system_instruction=system,
                temperature=0,
                response_mime_type="application/json",
                response_json_schema=schema,
            ),
        )
        if not response.text:
            raise ValueError("model returned an empty response")
        return response.text


def is_retryable(exc: Exception) -> bool:
    """Transient errors (rate limit, server, timeout, bad JSON) are retried; auth/permission/bad-request are not."""
    status = getattr(exc, "code", None)
    return not (isinstance(status, int) and status in _NON_RETRYABLE_STATUS)


def chunk_text(text: str, max_chars: int) -> list[str]:
    """Split ``text`` into chunks of at most ``max_chars``, on line boundaries where possible."""
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.splitlines(keepends=True):
        while len(line) > max_chars:  # a single huge line: hard split
            if current:
                chunks.append("".join(current))
                current, size = [], 0
            chunks.append(line[:max_chars])
            line = line[max_chars:]
        if size + len(line) > max_chars and current:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line)
    if current:
        chunks.append("".join(current))
    return chunks


def _parse_issue(field: str, raw: object, kind: str) -> IssueData:
    code = "INVALID_DATE" if kind == "date" else "INVALID_NUMBER"
    return IssueData(code=code, severity="warning", field=field, message=f"LLM returned an unparseable {kind} for '{field}'; value dropped", actual=str(raw))


def parse_llm_payload(data: dict[str, Any], ocr_confidence: float | None) -> tuple[InvoiceExtraction, list[IssueData]]:
    """Normalise the model's JSON into ``InvoiceExtraction``. Unparseable values become null + an issue."""
    issues: list[IssueData] = []
    values: dict[str, Any] = {}
    for name in INVOICE_SCALAR_FIELDS:
        raw = data.get(name)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        if name == "invoice_date":
            value: Any = parse_date(raw)
            kind = "date"
        elif name in MONEY_FIELDS:
            value, kind = parse_amount(raw), "number"
        elif name == "currency":
            value, kind = normalize_currency(raw), "currency"
        else:
            value, kind = clean_string(raw), "text"
        if value is None:
            if kind in ("date", "number"):
                issues.append(_parse_issue(name, raw, kind))
            continue
        values[name] = value

    items = []
    for raw_item in data.get("line_items") or []:
        if not isinstance(raw_item, dict):
            continue
        item = LineItemData(
            description=clean_string(raw_item.get("description")),
            quantity=parse_amount(raw_item.get("quantity")),
            unit_price=parse_amount(raw_item.get("unit_price")),
            amount=parse_amount(raw_item.get("amount")),
        )
        if not item.is_empty():
            items.append(item)

    reported = data.get("confidence") if isinstance(data.get("confidence"), dict) else {}
    scale = ocr_confidence if ocr_confidence is not None else 1.0
    confidence: dict[str, float] = {}
    for name in values:
        raw_conf = reported.get(name)
        conf = float(raw_conf) if isinstance(raw_conf, (int, float, Decimal)) and not isinstance(raw_conf, bool) else DEFAULT_FIELD_CONFIDENCE
        confidence[name] = round(min(max(conf, 0.0), 1.0) * scale, 4)
    if items:
        confidence["line_items"] = round(DEFAULT_FIELD_CONFIDENCE * scale, 4)
    extraction = InvoiceExtraction(
        **values,
        line_items=items,
        field_confidence=confidence,
        field_source={name: "llm" for name in confidence},
        extraction_method="llm",
    )
    return extraction, issues


def merge_extractions(parts: list[InvoiceExtraction]) -> InvoiceExtraction:
    """Merge per-chunk results: per field the most confident value (header fields prefer earlier chunks,
    money fields later ones, where totals usually are); line items are concatenated in order."""
    if len(parts) == 1:
        return parts[0]
    merged = InvoiceExtraction(extraction_method="llm")
    for name in INVOICE_SCALAR_FIELDS:
        ordered = list(reversed(parts)) if name in MONEY_FIELDS else parts
        best: InvoiceExtraction | None = None
        for part in ordered:
            if getattr(part, name) is not None and (best is None or part.field_confidence.get(name, 0) > best.field_confidence.get(name, 0)):
                best = part
        if best is not None:
            setattr(merged, name, getattr(best, name))
            merged.field_confidence[name] = best.field_confidence.get(name, 0.0)
            merged.field_source[name] = "llm"
    merged.line_items = [item for part in parts for item in part.line_items]
    if merged.line_items:
        merged.field_confidence["line_items"] = min(p.field_confidence["line_items"] for p in parts if p.line_items)
        merged.field_source["line_items"] = "llm"
    return merged


class LlmExtractor:
    """Runs the prompt over a segment's text (chunked if needed) and returns the merged extraction."""

    def __init__(
        self,
        client: LlmClient,
        max_retries: int = 3,
        retry_base_seconds: float = 1.0,
        max_chunk_chars: int = 30000,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds
        self.max_chunk_chars = max_chunk_chars
        self._sleep = sleep

    def _call(self, prompt: str) -> dict[str, Any]:
        """Call the model with exponential backoff; raise ``LlmError`` when attempts are exhausted."""
        last: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                data = json.loads(self.client.generate_json(SYSTEM_PROMPT, prompt, RESPONSE_SCHEMA), parse_float=Decimal)
                if not isinstance(data, dict):
                    raise ValueError("model JSON is not an object")
                return data
            except Exception as exc:  # SDK, network and JSON errors all end up here
                last = exc
                if not is_retryable(exc):
                    break
                logger.warning("LLM attempt %d/%d failed: %s", attempt, self.max_retries, exc)
                if attempt < self.max_retries:
                    self._sleep(self.retry_base_seconds * 2 ** (attempt - 1))
        raise LlmError(f"{type(last).__name__}: {str(last)[:300]}") from last

    def extract(self, text: str, ocr_confidence: float | None = None) -> tuple[InvoiceExtraction, list[IssueData]]:
        """Extract one invoice from ``text``. Returns the (ungrounded) extraction and parse issues."""
        chunks = chunk_text(text, self.max_chunk_chars)
        parts, issues = [], []
        for number, chunk in enumerate(chunks, start=1):
            data = self._call(build_user_prompt(chunk, number, len(chunks)))
            part, part_issues = parse_llm_payload(data, ocr_confidence)
            parts.append(part)
            issues.extend(part_issues)
        return merge_extractions(parts), issues
