"""Daily budget sweep scheduled with APScheduler."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from config import Settings
from db.store import Store
from finance.budgets import notify_budget_threshold
from finance.money import month_key

LOGGER = logging.getLogger(__name__)


async def run_budget_sweep(
    store: Store,
    bot: Bot,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> int:
    """Send newly crossed budget warnings once per chat, category, and month."""

    reference = (now or datetime.now(UTC)).astimezone(UTC)
    month = month_key(reference)
    sent = 0
    for chat_id in await store.list_chat_ids_with_budgets():
        budgets = await store.list_budgets(chat_id)
        for budget in budgets:
            async def notify(text: str, chat_id: int = chat_id) -> None:
                await bot.send_message(chat_id, text, parse_mode="HTML")

            try:
                result = await notify_budget_threshold(
                    store,
                    chat_id=chat_id,
                    category=budget.category,
                    month=month,
                    currency=settings.default_currency,
                    notify=notify,
                )
            except TelegramAPIError:
                LOGGER.warning("budget_alert_send_failed", extra={"chat_id": chat_id})
                continue
            except Exception:
                LOGGER.exception("budget_sweep_failed", extra={"chat_id": chat_id})
                continue
            if result is not None:
                sent += 1
    return sent


def build_scheduler(store: Store, bot: Bot, settings: Settings) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_job(
        run_budget_sweep,
        CronTrigger(hour=settings.budget_alert_hour_utc, minute=0, timezone="UTC"),
        args=[store, bot, settings],
        id="daily-budget-sweep",
        name="daily budget sweep",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    return scheduler
