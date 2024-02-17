"""Validated models for parsed receipts."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Severity = Literal["info", "warning", "error"]


class ReceiptParseError(ValueError):
    """Raised when text cannot be turned into a usable receipt draft."""


class ParseIssue(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str = Field(min_length=1, max_length=48)
    message: str = Field(min_length=1, max_length=240)
    severity: Severity = "warning"


class ParsedItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, max_length=120)
    quantity: Decimal = Field(gt=0, le=10_000)
    unit_price_cents: int = Field(ge=0)
    total_cents: int = Field(ge=0)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Item name cannot be empty")
        return cleaned

    @property
    def quantity_milli(self) -> int:
        return int((self.quantity * 1000).to_integral_value(rounding=ROUND_HALF_UP))


class ReceiptDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    merchant: str = Field(min_length=1, max_length=120)
    receipt_date: date
    currency: str = Field(min_length=3, max_length=3)
    items: tuple[ParsedItem, ...] = Field(min_length=1)
    subtotal_cents: int = Field(ge=0)
    tax_cents: int = Field(ge=0)
    tip_cents: int = Field(ge=0)
    total_cents: int = Field(ge=0)
    source: Literal["ocr", "manual_text"] = "ocr"
    issues: tuple[ParseIssue, ...] = ()

    @field_validator("merchant")
    @classmethod
    def _clean_merchant(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Merchant cannot be empty")
        return cleaned

    @field_validator("currency")
    @classmethod
    def _normalize_currency(cls, value: str) -> str:
        return value.upper()

    @property
    def item_total_cents(self) -> int:
        return sum(item.total_cents for item in self.items)

    @property
    def balanced(self) -> bool:
        return self.subtotal_cents + self.tax_cents + self.tip_cents == self.total_cents

    @property
    def has_errors(self) -> bool:
        return any(issue.severity == "error" for issue in self.issues)
