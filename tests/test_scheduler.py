"""Scheduler wiring and budget sweep tests."""

from __future__ import annotations

from datetime import UTC, date, datetime

from bot.scheduler import build_scheduler, run_budget_sweep
from config import Settings
from db.store import Store
from tests.conftest import make_bot, seed_group, sent_texts


async def _seed_budget_and_expense(store: Store) -> None:
    await seed_group(store, ((1, "Aria"), (2, "Sam")))
    await store.upsert_budget(-1001, "dining", 1000)
    await store.create_expense(
        chat_id=-1001,
        payer_user_id=1,
        amount_cents=900,
        currency="USD",
        note="Team dinner",
        category="dining",
        spent_on=date(2024, 2, 10),
        shares=[(1, 450), (2, 450)],
    )


def test_scheduler_registers_one_utc_budget_job(store: Store, settings: Settings) -> None:
    scheduler = build_scheduler(store, make_bot(), settings)
    job = scheduler.get_job("daily-budget-sweep")
    assert job is not None
    assert str(job.trigger.timezone) == "UTC"
    assert f"hour='{settings.budget_alert_hour_utc}'" in str(job.trigger)
    assert job.max_instances == 1
    assert job.coalesce is True


async def test_budget_sweep_sends_once_and_is_idempotent(store: Store, settings: Settings) -> None:
    await _seed_budget_and_expense(store)
    bot = make_bot()
    now = datetime(2024, 2, 15, 9, 0, tzinfo=UTC)
    first = await run_budget_sweep(store, bot, settings, now=now)
    assert first == 1
    messages = sent_texts(bot.session)
    assert len(messages) == 1
    assert "Budget alert" in messages[0]
    assert "90.0%" in messages[0]
    second = await run_budget_sweep(store, bot, settings, now=now)
    assert second == 0
    assert len(sent_texts(bot.session)) == 1
