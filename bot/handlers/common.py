"""Shared parsing helpers for command handlers."""

from __future__ import annotations

import re
from datetime import date

from aiogram.types import Message

from db.models import ItemInput, ReceiptIssue, ReceiptRecord
from finance.money import MoneyError, current_month, parse_amount_to_cents, parse_month
from ocr.models import ParseIssue, ReceiptDraft


class CommandError(ValueError):
    """Raised when a command payload cannot be parsed."""


def command_payload(message: Message) -> str:
    text = (message.text or "").strip()
    if not text:
        return ""
    parts = text.split(maxsplit=1)
    return parts[1].strip() if len(parts) == 2 else ""


def parse_receipt_id(value: str) -> int:
    token = value.strip().split(maxsplit=1)[0] if value.strip() else ""
    try:
        receipt_id = int(token)
    except ValueError as exc:
        raise CommandError("Receipt ID must be a positive integer") from exc
    if receipt_id <= 0:
        raise CommandError("Receipt ID must be a positive integer")
    return receipt_id


def parse_month_argument(value: str, *, today: date | None = None) -> str:
    token = value.strip().split(maxsplit=1)[0] if value.strip() else ""
    if not token:
        return current_month(today)
    return parse_month(token, today)


def draft_items(draft: ReceiptDraft) -> list[ItemInput]:
    return [
        ItemInput(
            name=item.name,
            quantity_milli=item.quantity_milli,
            unit_price_cents=item.unit_price_cents,
            total_cents=item.total_cents,
        )
        for item in draft.items
    ]


def to_receipt_issue(issue: ParseIssue) -> ReceiptIssue:
    return ReceiptIssue(code=issue.code, message=issue.message, severity=issue.severity)


def merged_reconciliation_issues(
    receipt: ReceiptRecord,
    *,
    item_total_cents: int,
    subtotal_cents: int,
    tax_cents: int,
    tip_cents: int,
    total_cents: int,
) -> list[ReceiptIssue]:
    from ocr.receipt_parser import reconciliation_issues

    preserved = [
        issue
        for issue in receipt.parse_issues
        if issue.code not in {"ITEM_SUBTOTAL_MISMATCH", "TOTAL_MISMATCH"}
    ]
    fresh = [
        to_receipt_issue(issue)
        for issue in reconciliation_issues(
            item_total_cents=item_total_cents,
            subtotal_cents=subtotal_cents,
            tax_cents=tax_cents,
            tip_cents=tip_cents,
            total_cents=total_cents,
        )
    ]
    return [*preserved, *fresh]


def parse_four_amounts(text: str) -> tuple[int, int, int, int]:
    tokens = [token for token in re.split(r"[;|\s]+", text.strip()) if token]
    if len(tokens) != 4:
        raise CommandError("Send four amounts: subtotal tax tip total")
    try:
        amounts = tuple(parse_amount_to_cents(token) for token in tokens)
    except MoneyError as exc:
        raise CommandError("Each amount must be a valid non-negative number") from exc
    subtotal, tax, tip, total = amounts
    if subtotal + tax + tip != total:
        raise CommandError("subtotal + tax + tip must equal the total")
    return subtotal, tax, tip, total
