"""Deterministic receipt OCR and text parsing.

Tesseract is used when available. The parser itself is pure and can be run on
typed text, which is the fallback when OCR is unavailable or unreadable.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime
from decimal import Decimal, DivisionByZero, InvalidOperation
from pathlib import Path

import pytesseract
from PIL import Image
from pydantic import ValidationError

from finance.money import detect_currency, parse_decimal, to_cents
from ocr.models import ParsedItem, ParseIssue, ReceiptDraft, ReceiptParseError

LOGGER = logging.getLogger(__name__)

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_ISO_DATE = re.compile(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b")
_SLASH_DATE = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](20\d{2})\b")
_MONTH_PATTERN = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
_TEXT_DATE = re.compile(
    rf"\b(\d{{1,2}})\s+{_MONTH_PATTERN}\s+(20\d{{2}})\b",
    re.I,
)
_US_TEXT_DATE = re.compile(
    rf"\b{_MONTH_PATTERN}\s+(\d{{1,2}}),?\s+(20\d{{2}})\b",
    re.I,
)
_NUMBER = re.compile(r"(?<![\d.,])(?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d{1,2})?(?![\d])")
_SUMMARY = re.compile(
    r"\b(?:subtotal|sub-total|total|totale|tax|vat|iva|gst|tip|gratuity|service|discount|"
    r"balance|change|cash|credit|debit|visa|mastercard|amex|invoice|order|table|server|"
    r"cashier|receipt|thank|amount\s+due|balance\s+due)\b",
    re.I,
)
_ADDRESS = re.compile(
    r"\b(?:street|st\.|road|rd\.|avenue|ave\.|boulevard|blvd|suite|floor|room|tel|phone|"
    r"www|http|branch|store\s*#|vat\s*#|tax\s*id)\b",
    re.I,
)
_SUBTOTAL_LABEL = re.compile(r"\b(?:subtotal|sub-total|net\s+total)\b", re.I)
_TAX_LABEL = re.compile(r"\b(?:sales\s+tax|tax|vat|iva|gst)\b", re.I)
_TIP_LABEL = re.compile(r"\b(?:tip|gratuity|service\s+charge)\b", re.I)
_TOTAL_LABEL = re.compile(r"^(?:grand\s+total|total|totale|amount\s+due|balance\s+due|to\s+pay)\b", re.I)
_QUANTITY_LINE = re.compile(r"^(?P<qty>\d+(?:[.,]\d+)?)\s*[xX×]\s*(?P<rest>.+)$")


def _clean_lines(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    normalized = "".join(
        character
        for character in normalized
        if character in "\n\t" or character.isprintable()
    )
    lines = []
    for raw in normalized.split("\n")[:400]:
        line = " ".join(raw.strip().split())
        if line:
            lines.append(line[:240])
    return lines


def _last_number(line: str) -> tuple[Decimal, str] | None:
    matches = list(_NUMBER.finditer(line))
    if not matches:
        return None
    match = matches[-1]
    try:
        value = parse_decimal(match.group(0))
    except ValueError:
        return None
    return value, line[: match.start()].strip(" \t-*:=$€£₹¥")


def _first_date(lines: list[str]) -> date | None:
    for line in lines:
        match = _ISO_DATE.search(line)
        if match:
            try:
                return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            except ValueError:
                continue
        match = _SLASH_DATE.search(line)
        if match:
            first, second, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
            day, month = (first, second) if first > 12 or second <= 12 else (second, first)
            try:
                return date(year, month, day)
            except ValueError:
                continue
        match = _TEXT_DATE.search(line)
        if match:
            try:
                return date(int(match.group(3)), _MONTHS[match.group(2).lower()[:3]], int(match.group(1)))
            except (ValueError, KeyError):
                continue
        match = _US_TEXT_DATE.search(line)
        if match:
            try:
                return date(int(match.group(3)), _MONTHS[match.group(1).lower()[:3]], int(match.group(2)))
            except (ValueError, KeyError):
                continue
    return None


def _find_merchant(lines: list[str]) -> str | None:
    for line in lines[:12]:
        if _ISO_DATE.search(line) or _SLASH_DATE.search(line) or _TEXT_DATE.search(line):
            continue
        if _last_number(line) is not None and not re.search(r"[A-Za-z]{2,}", line):
            continue
        if _SUMMARY.search(line) or _ADDRESS.search(line):
            continue
        letters = re.sub(r"[^A-Za-z]", "", line)
        if len(letters) < 2:
            continue
        candidate = line.strip(" -:,*$€£₹¥")
        if 2 <= len(candidate) <= 80:
            return candidate
    return None


def _parse_quantity_line(line: str) -> ParsedItem | None:
    match = _QUANTITY_LINE.match(line)
    if match is None:
        return None
    rest = match.group("rest").strip()
    if _SUMMARY.search(rest):
        return None
    quantity = parse_decimal(match.group("qty"))
    if quantity <= 0:
        return None
    if "@" in rest:
        name_part, numbers_part = rest.split("@", 1)
        numbers = list(_NUMBER.finditer(numbers_part))
        if not numbers:
            return None
        unit_value = parse_decimal(numbers[0].group(0))
        total_value = (
            parse_decimal(numbers[1].group(0)) if len(numbers) > 1 else unit_value * quantity
        )
        name = name_part.strip(" -:*")
    else:
        extracted = _last_number(rest)
        if extracted is None:
            return None
        total_value, name = extracted
        name = name.strip(" -:*")
        try:
            unit_value = total_value / quantity
        except (DivisionByZero, InvalidOperation):
            return None
    if total_value < 0 or unit_value < 0:
        return None
    try:
        total_cents = to_cents(total_value)
        unit_cents = to_cents(unit_value)
    except ValueError:
        return None
    if not name or len(name) > 120:
        return None
    return ParsedItem(
        name=name,
        quantity=quantity,
        unit_price_cents=unit_cents,
        total_cents=total_cents,
    )


def _parse_generic_item(line: str) -> ParsedItem | None:
    if _SUMMARY.search(line) or _ADDRESS.search(line):
        return None
    if _ISO_DATE.search(line) or _SLASH_DATE.search(line) or _TEXT_DATE.search(line):
        return None
    extracted = _last_number(line)
    if extracted is None:
        return None
    amount, name = extracted
    name = name.strip(" -:*")
    if not name or len(name) > 120 or len(re.sub(r"[^A-Za-z]", "", name)) < 2:
        return None
    if re.search(r"\d{4,}", name):
        return None
    if amount < 0:
        return None
    try:
        cents = to_cents(amount)
    except ValueError:
        return None
    if cents == 0 and not re.search(r"[A-Za-z]", name):
        return None
    return ParsedItem(name=name, quantity=Decimal("1"), unit_price_cents=cents, total_cents=cents)


def _parse_items(lines: list[str]) -> list[ParsedItem]:
    items: list[ParsedItem] = []
    for line in lines:
        if _SUMMARY.search(line) or _ADDRESS.search(line):
            continue
        if _ISO_DATE.search(line) or _SLASH_DATE.search(line) or _TEXT_DATE.search(line):
            continue
        item = _parse_quantity_line(line)
        if item is None:
            item = _parse_generic_item(line)
        if item is not None:
            items.append(item)
    return items


def _labeled_amount(lines: list[str], pattern: re.Pattern[str]) -> int | None:
    found: int | None = None
    for line in lines:
        if pattern.search(line) is None:
            continue
        if "%" in line:
            continue
        extracted = _last_number(line)
        if extracted is None:
            continue
        amount, _ = extracted
        if amount < 0:
            raise ReceiptParseError("Receipt contains a negative total")
        found = to_cents(amount)
    return found


def reconciliation_issues(
    *,
    item_total_cents: int,
    subtotal_cents: int,
    tax_cents: int,
    tip_cents: int,
    total_cents: int,
) -> list[ParseIssue]:
    """Return blocking issues for a receipt whose amounts do not reconcile."""

    issues: list[ParseIssue] = []
    if item_total_cents != subtotal_cents:
        delta = subtotal_cents - item_total_cents
        issues.append(
            ParseIssue(
                code="ITEM_SUBTOTAL_MISMATCH",
                message=(
                    f"Line items total {item_total_cents} cents but the subtotal is "
                    f"{subtotal_cents} cents (difference {delta})."
                ),
                severity="error",
            )
        )
    if subtotal_cents + tax_cents + tip_cents != total_cents:
        expected = subtotal_cents + tax_cents + tip_cents
        issues.append(
            ParseIssue(
                code="TOTAL_MISMATCH",
                message=(
                    f"Subtotal, tax, and tip total {expected} cents but the receipt total is "
                    f"{total_cents} cents (difference {total_cents - expected})."
                ),
                severity="error",
            )
        )
    return issues


def parse_receipt_text(
    text: str,
    *,
    default_currency: str = "USD",
    today: date | None = None,
    source: str = "ocr",
) -> ReceiptDraft:
    """Parse receipt text into a validated draft.

    Missing tax or date values are reported as issues. Mismatched totals are
    retained exactly as printed and marked with blocking issues; the parser
    never rewrites a total to make the arithmetic look correct.
    """

    if source not in {"ocr", "manual_text"}:
        raise ValueError("source must be 'ocr' or 'manual_text'")
    lines = _clean_lines(text)
    if len(lines) < 2:
        raise ReceiptParseError("Receipt text is empty or too short")
    merchant = _find_merchant(lines)
    if merchant is None:
        raise ReceiptParseError("Could not identify the merchant name")
    items = _parse_items(lines)
    if not items:
        raise ReceiptParseError("No line items were detected")
    item_total = sum(item.total_cents for item in items)
    if item_total <= 0:
        raise ReceiptParseError("Line items total zero")

    issues: list[ParseIssue] = []
    receipt_date = _first_date(lines)
    if receipt_date is None:
        receipt_date = today or datetime.now(UTC).date()
        issues.append(
            ParseIssue(
                code="DATE_NOT_FOUND",
                message="No receipt date was detected; today's UTC date is used.",
                severity="warning",
            )
        )

    subtotal = _labeled_amount(lines, _SUBTOTAL_LABEL)
    tax = _labeled_amount(lines, _TAX_LABEL)
    tip = _labeled_amount(lines, _TIP_LABEL)
    total = _labeled_amount(lines, _TOTAL_LABEL)

    if tax is None:
        tax = 0
        issues.append(
            ParseIssue(
                code="TAX_NOT_FOUND",
                message="No tax line was detected; tax is treated as zero.",
                severity="warning",
            )
        )
    if tip is None:
        tip = 0
    if subtotal is None:
        subtotal = item_total
        issues.append(
            ParseIssue(
                code="SUBTOTAL_DERIVED",
                message="No subtotal line was detected; the line item total is used.",
                severity="info",
            )
        )
    if total is None:
        total = subtotal + tax + tip
        issues.append(
            ParseIssue(
                code="TOTAL_DERIVED",
                message="No total line was detected; subtotal plus tax and tip is used.",
                severity="warning",
            )
        )
    if total <= 0:
        raise ReceiptParseError("Receipt total must be positive")

    issues.extend(
        reconciliation_issues(
            item_total_cents=item_total,
            subtotal_cents=subtotal,
            tax_cents=tax,
            tip_cents=tip,
            total_cents=total,
        )
    )
    currency = detect_currency("\n".join(lines), default_currency)
    try:
        return ReceiptDraft(
            merchant=merchant,
            receipt_date=receipt_date,
            currency=currency,
            items=tuple(items),
            subtotal_cents=subtotal,
            tax_cents=tax,
            tip_cents=tip,
            total_cents=total,
            source=source,
            issues=tuple(issues),
        )
    except ValidationError as exc:
        raise ReceiptParseError("Receipt values failed validation") from exc


def extract_receipt_text(
    image: Image.Image | str | Path,
    *,
    languages: str = "eng",
    psm: int = 6,
) -> str | None:
    """Run Tesseract and return cleaned text, or None when OCR is unavailable."""

    try:
        text = pytesseract.image_to_string(image, lang=languages, config=f"--psm {psm}")
    except (
        pytesseract.TesseractNotFoundError,
        pytesseract.TesseractError,
        OSError,
        RuntimeError,
    ):
        LOGGER.warning("ocr_unavailable", extra={"language": languages, "psm": psm})
        return None
    cleaned = text.strip()
    return cleaned or None


def has_optical_engine() -> bool:
    """Return whether a usable Tesseract binary is installed."""

    try:
        pytesseract.get_tesseract_version()
    except (pytesseract.TesseractNotFoundError, OSError):
        return False
    return True
