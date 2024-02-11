"""Typed domain records returned by the persistence layer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_today() -> date:
    return utc_now().date()


def iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="seconds")


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_date(value: str) -> date:
    return date.fromisoformat(value)


@dataclass(frozen=True, slots=True)
class UserRecord:
    user_id: int
    username: str | None
    display_name: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ChatRecord:
    chat_id: int
    title: str | None
    chat_type: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MemberRecord:
    chat_id: int
    user_id: int
    display_name: str
    joined_at: datetime


@dataclass(frozen=True, slots=True)
class ItemInput:
    name: str
    quantity_milli: int
    unit_price_cents: int
    total_cents: int


@dataclass(frozen=True, slots=True)
class ReceiptIssue:
    code: str
    message: str
    severity: str = "warning"


@dataclass(frozen=True, slots=True)
class ReceiptRecord:
    id: int
    chat_id: int
    created_by: int
    merchant: str
    receipt_date: date
    currency: str
    subtotal_cents: int
    tax_cents: int
    tip_cents: int
    total_cents: int
    status: str
    category: str
    split_mode: str
    source: str
    parse_issues: tuple[ReceiptIssue, ...]
    created_at: datetime
    updated_at: datetime
    finalized_at: datetime | None = None

    @property
    def has_errors(self) -> bool:
        return any(issue.severity == "error" for issue in self.parse_issues)

    @property
    def balanced(self) -> bool:
        return self.subtotal_cents + self.tax_cents + self.tip_cents == self.total_cents


@dataclass(frozen=True, slots=True)
class ItemRecord:
    id: int
    receipt_id: int
    position: int
    name: str
    quantity_milli: int
    unit_price_cents: int
    total_cents: int


@dataclass(frozen=True, slots=True)
class ParticipantRecord:
    id: int
    receipt_id: int
    user_id: int | None
    display_name: str
    is_guest: bool
    added_by_user_id: int | None
    created_at: datetime

    @property
    def is_registered(self) -> bool:
        return self.user_id is not None


@dataclass(frozen=True, slots=True)
class ShareRecord:
    item_id: int
    participant_id: int


@dataclass(frozen=True, slots=True)
class AllocationInput:
    participant_id: int
    subtotal_cents: int
    tax_cents: int
    tip_cents: int
    total_cents: int


@dataclass(frozen=True, slots=True)
class AllocationRecord:
    id: int
    receipt_id: int
    participant_id: int
    display_name: str
    is_guest: bool
    subtotal_cents: int
    tax_cents: int
    tip_cents: int
    total_cents: int


@dataclass(frozen=True, slots=True)
class ExpenseShareRecord:
    expense_id: int
    user_id: int
    amount_cents: int


@dataclass(frozen=True, slots=True)
class ExpenseRecord:
    id: int
    chat_id: int
    payer_user_id: int
    amount_cents: int
    currency: str
    note: str
    category: str
    spent_on: date
    receipt_id: int | None
    created_at: datetime
    shares: tuple[ExpenseShareRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class SettlementRecord:
    id: int
    chat_id: int
    from_user_id: int
    to_user_id: int
    amount_cents: int
    currency: str
    status: str
    note: str
    created_at: datetime
    paid_at: datetime | None = None
    from_display_name: str = ""
    to_display_name: str = ""


@dataclass(frozen=True, slots=True)
class BudgetRecord:
    id: int
    chat_id: int
    category: str
    monthly_limit_cents: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class BalanceRow:
    user_id: int
    display_name: str
    net_cents: int


@dataclass(frozen=True, slots=True)
class CategoryTotal:
    category: str
    total_cents: int


@dataclass(frozen=True, slots=True)
class MonthlySummary:
    month: str
    currency: str
    total_cents: int
    receipt_count: int
    expense_count: int
    categories: tuple[CategoryTotal, ...]


@dataclass(frozen=True, slots=True)
class ExportItem:
    receipt_id: int
    merchant: str
    receipt_date: date
    name: str
    quantity_milli: int
    unit_price_cents: int
    total_cents: int


@dataclass(frozen=True, slots=True)
class ExportAllocation:
    receipt_id: int
    merchant: str
    participant_name: str
    is_guest: bool
    subtotal_cents: int
    tax_cents: int
    tip_cents: int
    total_cents: int


@dataclass(frozen=True, slots=True)
class ExportDataset:
    chat_id: int
    chat_title: str
    month: str
    currency: str
    receipts: tuple[ReceiptRecord, ...]
    items: tuple[ExportItem, ...]
    allocations: tuple[ExportAllocation, ...]
    settlements: tuple[SettlementRecord, ...]
    category_totals: tuple[CategoryTotal, ...]
    total_cents: int
    expense_count: int
    receipt_count: int


@dataclass(frozen=True, slots=True)
class FinalizedReceipt:
    receipt: ReceiptRecord
    expense: ExpenseRecord


@dataclass(frozen=True, slots=True)
class ExportJobRecord:
    id: int
    chat_id: int
    user_id: int
    kind: str
    month: str
    status: str
    file_name: str
    row_count: int
    created_at: datetime
    completed_at: datetime | None = None
    error_message: str | None = None


@dataclass(frozen=True, slots=True)
class ChatBudgetSummary:
    budget: BudgetRecord
    spent_cents: int
