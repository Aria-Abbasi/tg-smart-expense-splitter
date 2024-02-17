"""Money parsing, formatting, and calendar helpers.

All monetary values are handled as integer minor units (cents). Decimal strings are
converted exactly once at a system boundary; no binary floating point is used.
"""

from __future__ import annotations

import calendar
import re
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CURRENCY_SYMBOLS: dict[str, str] = {
    "US$": "USD",
    "C$": "CAD",
    "A$": "AUD",
    "€": "EUR",
    "£": "GBP",
    "₹": "INR",
    "¥": "JPY",
    "$": "USD",
}

CURRENCY_CODES = frozenset({"USD", "EUR", "GBP", "CAD", "AUD", "INR", "JPY"})
_CENT = Decimal("0.01")
_NUMBER_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d+)?$")


class MoneyError(ValueError):
    """Raised when a monetary value cannot be parsed safely."""


def detect_currency(text: str, default: str = "USD") -> str:
    """Detect an ISO currency from common symbols or explicit codes in text."""

    upper = text.upper()
    for code in sorted(CURRENCY_CODES, key=len, reverse=True):
        if re.search(rf"\b{code}\b", upper):
            return code
    for symbol in ("US$", "C$", "A$", "€", "£", "₹", "¥", "$"):
        if symbol in text:
            return CURRENCY_SYMBOLS[symbol]
    return default.upper()


def parse_decimal(token: str) -> Decimal:
    """Parse a decimal that may use a comma decimal separator or grouping marks."""

    cleaned = token.strip().replace("\u00a0", "").replace(" ", "")
    cleaned = re.sub(r"(?i)\b(?:usd|eur|gbp|cad|aud|inr|jpy)\b", "", cleaned)
    cleaned = re.sub(r"^[\$€£₹¥]+", "", cleaned)
    cleaned = re.sub(r"[\$€£₹¥]+$", "", cleaned)
    if not cleaned:
        raise MoneyError("Empty monetary value")
    if not _NUMBER_RE.fullmatch(cleaned):
        raise MoneyError(f"Unsupported monetary value: {token!r}")
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and 1 <= len(parts[1]) <= 2:
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise MoneyError(f"Unsupported monetary value: {token!r}") from exc
    if not value.is_finite():
        raise MoneyError("Monetary value must be finite")
    return value


def to_cents(amount: Decimal) -> int:
    """Convert a decimal amount to integer cents using half-up rounding."""

    if not amount.is_finite():
        raise MoneyError("Monetary value must be finite")
    return int((amount.quantize(_CENT, rounding=ROUND_HALF_UP) * 100).to_integral_value())


def parse_amount_to_cents(token: str) -> int:
    """Parse a user-supplied amount and return non-negative integer cents."""

    cents = to_cents(parse_decimal(token))
    if cents < 0:
        raise MoneyError("Amount must be zero or greater")
    return cents


def amount_to_decimal(cents: int) -> Decimal:
    return (Decimal(cents) / Decimal(100)).quantize(_CENT)


def format_amount(cents: int) -> str:
    """Format integer cents as a bare two-decimal amount."""

    return f"{amount_to_decimal(cents):.2f}"


def format_cents(cents: int, currency: str = "USD", *, signed: bool = False) -> str:
    """Format cents with a familiar currency symbol."""

    symbol = {
        "USD": "$",
        "EUR": "€",
        "GBP": "£",
        "CAD": "C$",
        "AUD": "A$",
        "INR": "₹",
        "JPY": "¥",
    }.get(currency.upper(), f"{currency.upper()} ")
    sign = "-" if cents < 0 else ("+" if signed and cents > 0 else "")
    absolute = abs(cents)
    return f"{sign}{symbol}{amount_to_decimal(absolute):,.2f}"


def month_key(value: date | datetime) -> str:
    return f"{value.year:04d}-{value.month:02d}"


def parse_month(text: str, today: date | None = None) -> str:
    """Parse YYYY-MM (or YYYY-M) into a normalized month key."""

    token = text.strip()
    match = re.fullmatch(r"(\d{4})-(\d{1,2})", token)
    if match is None:
        raise MoneyError("Month must be formatted as YYYY-MM")
    year, month = int(match.group(1)), int(match.group(2))
    if not 2000 <= year <= 2100:
        raise MoneyError("Month year must be between 2000 and 2100")
    if not 1 <= month <= 12:
        raise MoneyError("Month must be between 01 and 12")
    return f"{year:04d}-{month:02d}"


def current_month(today: date | None = None) -> str:
    return month_key(today or datetime.now(UTC).date())


def format_month(month: str) -> str:
    year, number = month.split("-")
    return f"{calendar.month_name[int(number)]} {year}"


def month_start(month: str) -> date:
    year, number = month.split("-")
    return date(int(year), int(number), 1)
