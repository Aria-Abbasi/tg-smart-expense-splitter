"""Monthly budget evaluation and threshold alerts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from finance.money import format_cents

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from db.store import Store

BudgetLevel = Literal["ok", "warning", "exceeded"]


@dataclass(frozen=True, slots=True)
class BudgetStatus:
    category: str
    limit_cents: int
    spent_cents: int
    level: BudgetLevel
    percent: float
    remaining_cents: int


def evaluate_budget(category: str, limit_cents: int, spent_cents: int) -> BudgetStatus:
    """Evaluate a budget at the 80 percent and 100 percent thresholds."""

    if limit_cents <= 0:
        raise ValueError("Budget limit must be positive")
    if spent_cents < 0:
        raise ValueError("Spent amount must be non-negative")
    percent = round(spent_cents * 100 / limit_cents, 1)
    if spent_cents >= limit_cents:
        level: BudgetLevel = "exceeded"
    elif spent_cents * 100 >= limit_cents * 80:
        level = "warning"
    else:
        level = "ok"
    return BudgetStatus(
        category=category,
        limit_cents=limit_cents,
        spent_cents=spent_cents,
        level=level,
        percent=percent,
        remaining_cents=limit_cents - spent_cents,
    )


def format_budget_alert(status: BudgetStatus, currency: str) -> str:
    label = status.category.title()
    return (
        f"Budget alert: {label} is at {status.percent:.1f}% "
        f"({format_cents(status.spent_cents, currency)} of "
        f"{format_cents(status.limit_cents, currency)})."
    )


def format_budget_line(status: BudgetStatus, currency: str) -> str:
    if status.level == "exceeded":
        suffix = "exceeded"
    elif status.level == "warning":
        suffix = "warning"
    else:
        suffix = "remaining " + format_cents(status.remaining_cents, currency)
    return (
        f"{status.category.title()}: {format_cents(status.spent_cents, currency)} / "
        f"{format_cents(status.limit_cents, currency)} ({status.percent:.1f}%, {suffix})"
    )


async def notify_budget_threshold(
    store: Store,
    *,
    chat_id: int,
    category: str,
    month: str,
    currency: str,
    notify: Callable[[str], Awaitable[None]] | None = None,
) -> tuple[BudgetStatus, BudgetLevel] | None:
    """Record and optionally send the highest newly crossed budget threshold."""

    budget = await store.get_budget(chat_id, category)
    if budget is None:
        return None
    spent = await store.monthly_spend(chat_id, month, currency, category=category)
    status = evaluate_budget(category, budget.monthly_limit_cents, spent)
    if status.level == "ok":
        return None

    if status.level == "exceeded":
        await store.record_budget_alert(chat_id, category, month, "warning")
        newly_recorded = await store.record_budget_alert(chat_id, category, month, "exceeded")
    else:
        newly_recorded = await store.record_budget_alert(chat_id, category, month, "warning")
    if not newly_recorded:
        return None
    if notify is not None:
        await notify(format_budget_alert(status, currency))
    return status, status.level
