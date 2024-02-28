"""Deterministic receipt parser and OCR adapter tests."""

from __future__ import annotations

from datetime import date

import pytesseract
import pytest
from PIL import Image

from ocr.models import ReceiptParseError
from ocr.receipt_parser import (
    extract_receipt_text,
    has_optical_engine,
    parse_receipt_text,
    reconciliation_issues,
)
from tests.conftest import read_fixture


def test_parse_cafe_fixture() -> None:
    draft = parse_receipt_text(read_fixture("receipt_cafe.txt"), today=date(2024, 2, 14))
    assert draft.merchant == "Blue Bottle Coffee"
    assert draft.receipt_date == date(2024, 2, 14)
    assert draft.currency == "USD"
    assert draft.subtotal_cents == 2475
    assert draft.tax_cents == 223
    assert draft.tip_cents == 400
    assert draft.total_cents == 3098
    assert draft.balanced
    assert not draft.has_errors
    assert [item.name for item in draft.items] == ["Latte", "Croissant", "Avocado Toast"]
    assert draft.items[0].quantity_milli == 2000
    assert draft.items[0].unit_price_cents == 450
    assert draft.items[0].total_cents == 900


def test_decimal_comma_fixture() -> None:
    draft = parse_receipt_text(
        read_fixture("receipt_decimal_comma.txt"),
        default_currency="EUR",
        today=date(2024, 2, 17),
    )
    assert draft.currency == "EUR"
    assert draft.subtotal_cents == 750
    assert draft.tax_cents == 75
    assert draft.tip_cents == 100
    assert draft.total_cents == 925
    assert draft.items[0].unit_price_cents == 250
    assert draft.items[1].total_cents == 500
    assert draft.balanced


def test_missing_tax_is_reported_not_invented() -> None:
    draft = parse_receipt_text(read_fixture("receipt_simple.txt"), today=date(2024, 2, 20))
    assert draft.tax_cents == 0
    assert any(issue.code == "TAX_NOT_FOUND" for issue in draft.issues)
    assert draft.total_cents == 1000
    assert draft.balanced


def test_mismatched_total_is_blocking() -> None:
    draft = parse_receipt_text(read_fixture("receipt_mismatch.txt"), today=date(2024, 2, 3))
    assert draft.total_cents == 650
    assert draft.balanced is False
    assert draft.has_errors
    codes = {issue.code for issue in draft.issues}
    assert "TOTAL_MISMATCH" in codes


def test_item_subtotal_mismatch_is_blocking() -> None:
    text = """Corner Store
Date: 2024-02-03
Milk   3.50
Bread  2.25
Subtotal 6.00
Total 6.00
"""
    draft = parse_receipt_text(text, today=date(2024, 2, 3))
    assert draft.has_errors
    assert any(issue.code == "ITEM_SUBTOTAL_MISMATCH" for issue in draft.issues)


def test_missing_date_uses_supplied_today_with_warning() -> None:
    text = """Corner Store
Milk 3.50
Subtotal 3.50
Total 3.50
"""
    draft = parse_receipt_text(text, today=date(2024, 5, 1))
    assert draft.receipt_date == date(2024, 5, 1)
    assert any(issue.code == "DATE_NOT_FOUND" for issue in draft.issues)


def test_unparseable_text_raises() -> None:
    with pytest.raises(ReceiptParseError):
        parse_receipt_text("   \n  ")
    with pytest.raises(ReceiptParseError):
        parse_receipt_text("Blue Bottle\nNo prices here\n")
    with pytest.raises(ReceiptParseError):
        parse_receipt_text("Blue Bottle\nDate: 2024-01-01\nFree item 0.00\nTotal 0.00\n")


def test_currency_symbols_and_month_names() -> None:
    text = """Café Milano
14 Feb 2024
Espresso 2.50
Cornetto 3.00
Subtotal 5.50
Tax 0.50
Total €6.00
"""
    draft = parse_receipt_text(text)
    assert draft.currency == "EUR"
    assert draft.receipt_date == date(2024, 2, 14)
    assert draft.total_cents == 600


def test_ocr_failure_returns_none(monkeypatch) -> None:
    def fail(*args, **kwargs):
        raise pytesseract.TesseractNotFoundError()

    monkeypatch.setattr(pytesseract, "image_to_string", fail)
    assert extract_receipt_text(Image.new("L", (10, 10), 255)) is None


def test_ocr_success_is_stripped(monkeypatch) -> None:
    monkeypatch.setattr(pytesseract, "image_to_string", lambda *a, **k: "  Receipt text  ")
    assert extract_receipt_text(Image.new("L", (10, 10), 255)) == "Receipt text"


def test_optical_engine_check(monkeypatch) -> None:
    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.3.0")
    assert has_optical_engine() is True

    def fail():
        raise pytesseract.TesseractNotFoundError()

    monkeypatch.setattr(pytesseract, "get_tesseract_version", fail)
    assert has_optical_engine() is False


def test_reconciliation_issue_messages() -> None:
    issues = reconciliation_issues(
        item_total_cents=1000,
        subtotal_cents=1100,
        tax_cents=100,
        tip_cents=0,
        total_cents=1300,
    )
    assert {issue.code for issue in issues} == {"ITEM_SUBTOTAL_MISMATCH", "TOTAL_MISMATCH"}
    assert all(issue.severity == "error" for issue in issues)
