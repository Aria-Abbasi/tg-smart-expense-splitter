"""Budget threshold and alert tests."""

from __future__ import annotations

from datetime import date

import pytest

from db.store import Store
from finance.budgets import (
    evaluate_budget,
    format_budget_alert,
    format_budget_line,
    notify_budget_threshold,
)
from tests.conftest import seed_group


def test_threshold_boundaries() -> None:
    assert evaluate_budget("dining", 1000, 799).level == "ok"
    assert evaluate_budget("dining", 1000, 800).level == "warning"
    assert evaluate_budget("dining", 1000, 999).level == "warning"
    assert evaluate_budget("dining", 1000, 1000).level == "exceeded"
    assert evaluate_budget("dining", 1000, 1200).percent == 120.0
    with pytest.raises(ValueError):
        evaluate_budget("dining", 0, 10)
    with pytest.raises(ValueError):
        evaluate_budget("dining", 100, -1)


def test_budget_text_helpers() -> None:
    status = evaluate_budget("dining", 1000, 850)
    assert "85.0%" in format_budget_alert(status, "USD")
    assert "Warning" not in format_budget_line(status, "USD")
    assert "warning" in format_budget_line(status, "USD")
    exceeded = evaluate_budget("dining", 1000, 1200)
    assert "exceeded" in format_budget_line(exceeded, "USD")


async def test_budget_alert_is_sent_once(store: Store) -> None:
    await seed_group(store)
    await store.upsert_budget(-1001, "dining", 1000)
    await store.create_expense(
        chat_id=-1001,
        payer_user_id=1,
        amount_cents=850,
        currency="USD",
        note="Dinner",
        category="dining",
        spent_on=date(2024, 2, 10),
        shares=[(1, 425), (2, 425)],
    )
    messages: list[str] = []

    async def notify(text: str) -> None:
        messages.append(text)

    first = await notify_budget_threshold(
        store,
        chat_id=-1001,
        category="dining",
        month="2024-02",
        currency="USD",
        notify=notify,
    )
    second = await notify_budget_threshold(
        store,
        chat_id=-1001,
        category="dining",
        month="2024-02",
        currency="USD",
        notify=notify,
    )
    assert first is not None and first[1] == "warning"
    assert second is None
    assert len(messages) == 1
    assert "85.0%" in messages[0]


async def test_jump_to_exceeded_records_both_levels(store: Store) -> None:
    await seed_group(store)
    await store.upsert_budget(-1001, "dining", 1000)
    await store.create_expense(
        chat_id=-1001,
        payer_user_id=1,
        amount_cents=1200,
        currency="USD",
        note="Dinner",
        category="dining",
        spent_on=date(2024, 2, 10),
        shares=[(1, 600), (2, 600)],
    )
    messages: list[str] = []

    async def notify(text: str) -> None:
        messages.append(text)

    result = await notify_budget_threshold(
        store,
        chat_id=-1001,
        category="dining",
        month="2024-02",
        currency="USD",
        notify=notify,
    )
    assert result is not None and result[1] == "exceeded"
    assert len(messages) == 1
    alerts = await store.list_budget_alerts(-1001)
    assert ("dining", "2024-02", "warning") in alerts
    assert ("dining", "2024-02", "exceeded") in alerts


async def test_monthly_spend_is_scoped_to_category_and_month(store: Store) -> None:
    await seed_group(store)
    for month_day, amount, category in (
        (date(2024, 2, 1), 500, "dining"),
        (date(2024, 2, 20), 300, "dining"),
        (date(2024, 2, 21), 900, "transport"),
        (date(2024, 3, 1), 700, "dining"),
    ):
        await store.create_expense(
            chat_id=-1001,
            payer_user_id=1,
            amount_cents=amount,
            currency="USD",
            note=category,
            category=category,
            spent_on=month_day,
            shares=[(1, amount // 2), (2, amount - amount // 2)],
        )
    assert await store.monthly_spend(-1001, "2024-02", "USD") == 1700
    assert await store.monthly_spend(-1001, "2024-02", "USD", category="dining") == 800
    totals = await store.monthly_category_totals(-1001, "2024-02", "USD")
    assert [(item.category, item.total_cents) for item in totals] == [
        ("transport", 900),
        ("dining", 800),
    ]
