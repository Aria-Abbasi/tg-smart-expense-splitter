"""Money parsing and formatting tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from finance.money import (
    MoneyError,
    amount_to_decimal,
    detect_currency,
    format_cents,
    format_month,
    parse_amount_to_cents,
    parse_decimal,
    parse_month,
    to_cents,
)


def test_parse_decimal_supports_commas_and_grouping() -> None:
    assert parse_decimal("1,234.56") == Decimal("1234.56")
    assert parse_decimal("1.234,56") == Decimal("1234.56")
    assert parse_decimal("7,50") == Decimal("7.50")
    assert parse_decimal("$ 12.00") == Decimal("12.00")


def test_money_conversion_rounds_half_up() -> None:
    assert to_cents(Decimal("12.345")) == 1235
    assert to_cents(Decimal("0.004")) == 0
    assert amount_to_decimal(3098) == Decimal("30.98")


def test_parse_amount_rejects_negative_and_garbage() -> None:
    assert parse_amount_to_cents("12.50") == 1250
    with pytest.raises(MoneyError):
        parse_amount_to_cents("-1.00")
    with pytest.raises(MoneyError):
        parse_amount_to_cents("twelve")


def test_currency_detection() -> None:
    assert detect_currency("Total € 12,50", "USD") == "EUR"
    assert detect_currency("TOTAL 10.00", "EUR") == "EUR"
    assert detect_currency("Total $12.00", "EUR") == "USD"


def test_formatting_and_months() -> None:
    assert format_cents(1234, "USD") == "$12.34"
    assert format_cents(-1234, "EUR") == "-€12.34"
    assert format_cents(500, "USD", signed=True) == "+$5.00"
    assert parse_month("2024-2") == "2024-02"
    assert format_month("2024-02") == "February 2024"
    assert parse_month("2024-02", today=date(2024, 3, 1)) == "2024-02"
    with pytest.raises(MoneyError):
        parse_month("2024-13")
    with pytest.raises(MoneyError):
        parse_month("February 2024")
