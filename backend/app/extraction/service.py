"""Extraction orchestration: LLM (when configured) -> grounding -> rule cross-check, or rules alone.

Spreadsheet records skip the LLM: their columns are already mapped, so values are only normalised.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from app.config import Settings
from app.extraction.grounding import ground_extraction
from app.extraction.llm_extractor import GeminiClient, LlmClient, LlmError, LlmExtractor
from app.extraction.normalize import clean_string, normalize_currency, normalize_text, parse_amount, parse_date
from app.extraction.rule_extractor import extract_rules
from app.extraction.segmenter import Segment
from app.ingestion.spreadsheet import SpreadsheetRecord
from app.schemas import INVOICE_SCALAR_FIELDS, MONEY_FIELDS, InvoiceExtraction, IssueData, LineItemData

DISAGREEMENT_FACTOR = 0.7  # LLM confidence is scaled by this when the rule extractor found a different value
SPREADSHEET_CONFIDENCE = 1.0


@dataclass
class ExtractionOutcome:
    """Result for one invoice: normalised fields, issues found during extraction, and notes for the event log."""

    invoice: InvoiceExtraction
    issues: list[IssueData] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _same(a: object, b: object) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return normalize_text(a) == normalize_text(b)
    return a == b


def cross_check(llm: InvoiceExtraction, rules: InvoiceExtraction) -> InvoiceExtraction:
    """Fill fields the LLM left null with rule values; lower LLM confidence where the two disagree."""
    result = llm.model_copy(deep=True)
    for name in INVOICE_SCALAR_FIELDS:
        llm_value, rule_value = getattr(result, name), getattr(rules, name)
        if rule_value is None:
            continue
        if llm_value is None:
            setattr(result, name, rule_value)
            result.field_confidence[name] = rules.field_confidence.get(name, 0.0)
            result.field_source[name] = "rules"
        elif not _same(llm_value, rule_value):
            result.field_confidence[name] = round(result.field_confidence.get(name, 0.0) * DISAGREEMENT_FACTOR, 4)
    if not result.line_items and rules.line_items:
        result.line_items = [item.model_copy() for item in rules.line_items]
        result.field_confidence["line_items"] = rules.field_confidence.get("line_items", 0.0)
        result.field_source["line_items"] = "rules"
    return result


class ExtractionService:
    """Extracts invoices from text segments and spreadsheet records."""

    def __init__(self, settings: Settings, llm_client: LlmClient | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        if llm_client is None and settings.llm_enabled:
            llm_client = GeminiClient(settings.gemini_api_key or "", settings.llm_model or "", settings.llm_timeout_seconds)
        self.llm: LlmExtractor | None = None
        if llm_client is not None:
            self.llm = LlmExtractor(
                llm_client,
                max_retries=settings.llm_max_retries,
                retry_base_seconds=settings.llm_retry_base_seconds,
                max_chunk_chars=settings.llm_max_chunk_chars,
                sleep=sleep,
            )

    @property
    def model_name(self) -> str | None:
        """Name of the LLM in use, or None in rules-only mode."""
        return self.llm.client.model if self.llm else None

    def extract_segment(self, segment: Segment) -> ExtractionOutcome:
        """Extract one invoice from a text segment. Never raises for LLM problems: falls back to rules."""
        rules, rule_issues = ground_extraction(extract_rules(segment), segment.text)
        if self.llm is None:
            return ExtractionOutcome(rules, rule_issues, ["rule-based extraction (no LLM configured)"])
        try:
            raw, parse_issues = self.llm.extract(segment.text, segment.ocr_confidence)
        except LlmError as exc:
            return ExtractionOutcome(rules, rule_issues, [f"LLM extraction failed, fell back to rules: {exc}"])
        grounded, ground_issues = ground_extraction(raw, segment.text)
        notes = [f"LLM extraction with {self.model_name}"]
        if ground_issues:
            notes.append(f"{len(ground_issues)} ungrounded LLM value(s) removed")
        return ExtractionOutcome(cross_check(grounded, rules), parse_issues + ground_issues, notes)

    def extract_spreadsheet(self, record: SpreadsheetRecord) -> ExtractionOutcome:
        """Normalise a spreadsheet record's raw strings. Unparseable dates/numbers become null + an issue."""
        return extract_spreadsheet_record(record)


def _invalid(code: str, field_name: str, raw: str) -> IssueData:
    kind = "date" if code == "INVALID_DATE" else "number"
    return IssueData(code=code, severity="error", field=field_name, message=f"Cell value for '{field_name}' is not a valid {kind}", actual=raw)


def extract_spreadsheet_record(record: SpreadsheetRecord) -> ExtractionOutcome:
    """Convert a ``SpreadsheetRecord`` (mapped columns, raw strings) to an ``InvoiceExtraction``."""
    issues: list[IssueData] = []
    values: dict[str, object] = {}
    for name in INVOICE_SCALAR_FIELDS:
        raw = record.fields.get(name)
        if not raw:
            continue
        if name == "invoice_date":
            value: object = parse_date(raw)
            if value is None:
                issues.append(_invalid("INVALID_DATE", name, raw))
        elif name in MONEY_FIELDS:
            value = parse_amount(raw)
            if value is None:
                issues.append(_invalid("INVALID_NUMBER", name, raw))
        elif name == "currency":
            value = normalize_currency(raw)
        else:
            value = clean_string(raw)
        if value is not None:
            values[name] = value

    items = []
    for position, line in enumerate(record.line_items):
        item = LineItemData(description=clean_string(line.get("description")))
        for name in ("quantity", "unit_price", "amount"):
            raw = line.get(name)
            if raw:
                parsed = parse_amount(raw)
                if parsed is None:
                    issues.append(_invalid("INVALID_NUMBER", f"line_items[{position}].{name}", raw))
                setattr(item, name, parsed)
        if not item.is_empty():
            items.append(item)

    confidence = {name: SPREADSHEET_CONFIDENCE for name in values}
    if items:
        confidence["line_items"] = SPREADSHEET_CONFIDENCE
    invoice = InvoiceExtraction(
        **values,
        line_items=items,
        field_confidence=confidence,
        field_source={name: "spreadsheet" for name in confidence},
        extraction_method="spreadsheet",
    )
    return ExtractionOutcome(invoice, issues, [f"spreadsheet record {record.source_ref} ({record.layout})"])
