"""Parsing and normalisation of raw invoice values: amounts, dates, currencies and free text.

Everything returns ``None`` for values that cannot be interpreted; nothing here guesses a value.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

# --- amounts --------------------------------------------------------------------------------------

_AMOUNT_TOKEN = re.compile(r"\d[\d,.]*\d|\d")
_THOUSANDS_COMMA = re.compile(r"^\d{1,3}(,\d{3})+$")
_INDIAN_COMMA = re.compile(r"^\d{1,2}(,\d{2})*,\d{3}$")
_THOUSANDS_DOT = re.compile(r"^\d{1,3}(\.\d{3})+$")
_AMOUNT_CLEAN = re.compile(r"^[^\d\-(]*|[^\d)]*$")


def _amount_interpretations(token: str) -> list[Decimal]:
    """All plausible readings of a digits-and-separators token, preferred reading first."""
    readings: list[str] = []
    if "," in token and "." in token:
        decimal_sep = "," if token.rfind(",") > token.rfind(".") else "."
        group_sep = "." if decimal_sep == "," else ","
        readings.append(token.replace(group_sep, "").replace(decimal_sep, "."))
    elif "," in token:
        if _THOUSANDS_COMMA.match(token) or _INDIAN_COMMA.match(token):
            readings.append(token.replace(",", ""))
        if token.count(",") == 1:
            readings.append(token.replace(",", "."))
    elif token.count(".") > 1:
        if _THOUSANDS_DOT.match(token):
            readings.append(token.replace(".", ""))
    else:
        readings.append(token)
        if _THOUSANDS_DOT.match(token):  # "1.234" may be European thousands
            readings.append(token.replace(".", ""))
    values = []
    for reading in readings:
        try:
            values.append(Decimal(reading))
        except InvalidOperation:
            continue
    return values


def parse_amount(value: object) -> Decimal | None:
    """Parse a money/quantity value ("1,234.50", "1.234,50", "BDT 1,200", "(100.00)", 12.5) to Decimal."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value)) if value == value and abs(value) != float("inf") else None
    text = unicodedata.normalize("NFKC", str(value)).strip().replace(" ", "").replace("−", "-")
    if not text:
        return None
    negative = text.startswith("-") or (text.startswith("(") and text.endswith(")"))
    core = _AMOUNT_CLEAN.sub("", text).strip("()-")
    if not core or not _AMOUNT_TOKEN.fullmatch(core):
        return None
    readings = _amount_interpretations(core)
    if not readings:
        return None
    return -readings[0] if negative else readings[0]


def amounts_in_text(text: str) -> set[Decimal]:
    """Every number that can be read from ``text`` under any separator convention (used for grounding)."""
    found: set[Decimal] = set()
    for token in _AMOUNT_TOKEN.findall(text):
        for reading in _amount_interpretations(token):
            found.add(reading.normalize())
    return found


# --- dates ----------------------------------------------------------------------------------------

_MONTHS = {
    name: index
    for index, names in enumerate(
        (
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december"),
        ),
        start=1,
    )
    for name in names
}
_MONTH_RE = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_ISO_DATE = re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")
_NUMERIC_DATE = re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})\b")
_DAY_MONTH_NAME = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s\-/.,]*({_MONTH_RE})[\s\-/.,]*(\d{{4}})\b", re.IGNORECASE)
_MONTH_NAME_DAY = re.compile(rf"\b({_MONTH_RE})[\s\-/.]*(\d{{1,2}})(?:st|nd|rd|th)?,?[\s\-/.]*(\d{{4}})\b", re.IGNORECASE)
DATE_PATTERN = re.compile("|".join(p.pattern for p in (_ISO_DATE, _NUMERIC_DATE, _DAY_MONTH_NAME, _MONTH_NAME_DAY)), re.IGNORECASE)


def _make_date(year: int, month: int, day: int) -> date | None:
    if year < 100:
        year += 2000
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _month(name: str) -> int:
    return _MONTHS.get(name.lower().rstrip("."), 0)


def date_candidates(text: str) -> list[date]:
    """Every date ``text`` can denote. Ambiguous numeric dates (03/04/2026) yield both readings, day-first first."""
    found: list[date] = []

    def add(value: date | None) -> None:
        if value and value not in found:
            found.append(value)

    for m in _ISO_DATE.finditer(text):
        add(_make_date(int(m[1]), int(m[2]), int(m[3])))
    for m in _NUMERIC_DATE.finditer(text):
        first, second, year = int(m[1]), int(m[2]), int(m[3])
        add(_make_date(year, second, first))  # day-first
        add(_make_date(year, first, second))  # month-first
    for m in _DAY_MONTH_NAME.finditer(text):
        add(_make_date(int(m[3]), _month(m[2]), int(m[1])))
    for m in _MONTH_NAME_DAY.finditer(text):
        add(_make_date(int(m[3]), _month(m[1]), int(m[2])))
    return found


def parse_date(value: object) -> date | None:
    """Parse one date value to ``date``. Numeric dates are read day-first unless only month-first is valid."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    candidates = date_candidates(text)
    return candidates[0] if candidates else None


# --- currency -------------------------------------------------------------------------------------

ISO_CURRENCIES = frozenset(
    "AED AUD BDT CAD CHF CNY DKK EUR GBP HKD IDR INR JPY KRW LKR MYR NOK NPR NZD PHP PKR QAR SAR SEK SGD THB TRY USD ZAR".split()
)
# Symbols/words that identify one currency unambiguously in this domain. "$" alone is read as USD.
CURRENCY_ALIASES: dict[str, str] = {
    "৳": "BDT", "tk": "BDT", "tk.": "BDT", "taka": "BDT",
    "€": "EUR", "euro": "EUR", "euros": "EUR",
    "£": "GBP", "us$": "USD", "$": "USD", "usd$": "USD",
    "₹": "INR", "rs": "INR", "rs.": "INR", "¥": "JPY",
}
_CODE_RE = re.compile(r"\b([A-Z]{3})\b")
_ALIAS_RE = re.compile(r"(৳|€|£|₹|¥|US\$|\$|\b(?:tk\.?|taka|euros?|rs\.?)(?=[\s\d]|$))", re.IGNORECASE)


def normalize_currency(value: object) -> str | None:
    """Map a currency code, symbol or word to an ISO 4217 code; None if not recognised."""
    if value is None:
        return None
    text = str(value).strip()
    if text.upper() in ISO_CURRENCIES:
        return text.upper()
    return CURRENCY_ALIASES.get(text.lower())


def currencies_in_text(text: str) -> list[str]:
    """ISO codes found in ``text`` (codes first, then symbols/words), in order of appearance, deduplicated."""
    found: list[str] = []
    for code in _CODE_RE.findall(text):
        if code in ISO_CURRENCIES and code not in found:
            found.append(code)
    for alias in _ALIAS_RE.findall(text):
        code = normalize_currency(alias)
        if code and code not in found:
            found.append(code)
    return found


# --- text -----------------------------------------------------------------------------------------

_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)


def normalize_text(value: str) -> str:
    """Casefold, NFKC, and reduce punctuation/whitespace runs to one space (for tolerant matching)."""
    text = unicodedata.normalize("NFKC", value).casefold().replace("_", " ")
    return _NON_WORD.sub(" ", text).strip()


def clean_string(value: object) -> str | None:
    """Strip and collapse whitespace; empty -> None."""
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def normalize_supplier(name: str | None) -> str | None:
    """Supplier key for duplicate detection: normalised text without common legal suffixes."""
    if not name:
        return None
    words = normalize_text(name).split()
    while words and words[-1] in {"ltd", "limited", "inc", "llc", "plc", "co", "corp", "corporation", "gmbh", "pvt", "private", "company"}:
        words.pop()
    return " ".join(words) or None
