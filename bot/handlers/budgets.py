"""Budget management and monthly report commands."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.handlers.common import CommandError, command_payload, parse_month_argument
from bot.keyboards import report_keyboard
from bot.rendering import budget_list_card, budget_saved_card, categories_text
from bot.services import Actor
from db.store import Store
from finance.budgets import evaluate_budget
from finance.categories import CATEGORIES, normalize_category
from finance.money import MoneyError, current_month, parse_amount_to_cents
from finance.reports import build_report_card, split_html_chunks

router = Router(name="budgets")


async def _statuses(store: Store, chat_id: int, month: str, currency: str):
    budgets = await store.list_budgets(chat_id)
    result = []
    for budget in budgets:
        spent = await store.monthly_spend(chat_id, month, currency, category=budget.category)
        result.append(evaluate_budget(budget.category, budget.monthly_limit_cents, spent))
    return result


@router.message(Command("budget"))
async def cmd_budget(
    message: Message,
    store: Store,
    actor: Actor,
    settings,
) -> None:
    payload = command_payload(message)
    month = current_month()
    if not payload:
        statuses = await _statuses(store, actor.chat_id, month, settings.default_currency)
        await message.answer(
            budget_list_card(actor.chat_title, settings.default_currency, statuses)
        )
        return
    parts = payload.split()
    if len(parts) < 2:
        await message.answer(
            "Usage: /budget <category> <monthly amount> or /budget <category> off\n"
            + categories_text()
        )
        return
    category = normalize_category(parts[0])
    if category is None or category not in CATEGORIES:
        await message.answer("Unknown category. " + categories_text())
        return
    raw_amount = parts[1].lower()
    if raw_amount in {"off", "0", "remove", "delete"}:
        removed = await store.delete_budget(actor.chat_id, category)
        await message.answer(
            f"Budget for {category} removed." if removed else f"No budget exists for {category}."
        )
        return
    try:
        limit = parse_amount_to_cents(parts[1])
    except MoneyError:
        await message.answer("Budget amount must be a positive number, for example 400.")
        return
    if limit <= 0:
        await message.answer("Budget amount must be greater than zero.")
        return
    budget = await store.upsert_budget(actor.chat_id, category, limit)
    spent = await store.monthly_spend(
        actor.chat_id, month, settings.default_currency, category=category
    )
    status = evaluate_budget(category, budget.monthly_limit_cents, spent)
    await message.answer(budget_saved_card(status, settings.default_currency))


@router.message(Command("report"))
async def cmd_report(
    message: Message,
    store: Store,
    actor: Actor,
    settings,
) -> None:
    payload = command_payload(message)
    try:
        month = parse_month_argument(payload)
    except (CommandError, MoneyError):
        await message.answer("Usage: /report [YYYY-MM]")
        return
    summary = await store.monthly_summary(actor.chat_id, month, settings.default_currency)
    statuses = await _statuses(store, actor.chat_id, month, settings.default_currency)
    card = build_report_card(
        summary,
        chat_title=actor.chat_title,
        budgets=statuses,
    )
    chunks = split_html_chunks(card)
    for index, chunk in enumerate(chunks):
        await message.answer(
            chunk,
            reply_markup=report_keyboard(month) if index == len(chunks) - 1 else None,
        )

