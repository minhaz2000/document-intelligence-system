"""Runtime prompt and JSON schema for LLM invoice extraction (copied verbatim into AI_DISCLOSURE.md)."""

from __future__ import annotations

from typing import Any

PROMPT_VERSION = "1"

SYSTEM_PROMPT = """You extract structured data from the text of ONE business invoice.
The text may come from OCR and may contain recognition errors, page headers/footers or table fragments.

Rules:
1. Copy values from the text. Use null when a value is not present in the text.
2. Never guess, infer or compute missing values. Do not calculate a subtotal, tax or total from other
   numbers, do not fill in a currency that is not written, and do not invent line items.
3. invoice_date: the issue date of the invoice (not the due date), formatted YYYY-MM-DD. If the written
   date is ambiguous (e.g. 03/04/2026), read it as day/month/year.
4. Amounts, quantities and prices: plain decimal strings without currency symbols or thousand separators,
   using "." as the decimal separator (e.g. "1,234.50" -> "1234.50", "1.234,50" -> "1234.50").
5. currency: an ISO 4217 code (e.g. BDT, USD, EUR) only if a code, symbol or currency word is written in the text; otherwise null.
6. supplier_name is the party issuing the invoice; customer_name is the party being billed.
7. line_items: one entry per billed line in the order they appear; omit subtotal/tax/total rows.
8. confidence: for each top-level field, a number from 0 to 1 for how clearly the text states the value
   (1 = explicitly labelled and legible, lower when OCR noise or layout makes it uncertain, 0 when null).
9. Return only JSON matching the schema."""

USER_PROMPT_TEMPLATE = """Invoice text (part {part} of {parts}):
<<<
{text}
>>>"""

_STRING = {"type": ["string", "null"]}
_SCALAR_FIELDS = ("invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency")

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **{name: _STRING for name in _SCALAR_FIELDS},
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {name: _STRING for name in ("description", "quantity", "unit_price", "amount")},
                "required": ["description", "quantity", "unit_price", "amount"],
            },
        },
        "confidence": {
            "type": "object",
            "properties": {name: {"type": "number", "minimum": 0, "maximum": 1} for name in _SCALAR_FIELDS},
        },
    },
    "required": [*_SCALAR_FIELDS, "line_items", "confidence"],
}


def build_user_prompt(text: str, part: int = 1, parts: int = 1) -> str:
    """Wrap (a chunk of) the segment text for the model."""
    return USER_PROMPT_TEMPLATE.format(text=text, part=part, parts=parts)
