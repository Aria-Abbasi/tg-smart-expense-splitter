"""Balance, settlement, payment, history, and identity commands."""

from __future__ import annotations

import html
import logging
import math

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.handlers.common import command_payload
from bot.keyboards import HistoryCB, SettlementCB, history_keyboard, settle_keyboard
from bot.rendering import balance_card, history_card, settle_card, whoami_card
from bot.services import Actor, edit_or_send
from db.models import utc_today
from db.store import ConflictError, NotFoundError, Store, StorePermissionError
from finance.budgets import notify_budget_threshold
from finance.categories import classify
from finance.debt_simplifier import BalanceError, simplify_debts
from finance.money import MoneyError, current_month, format_cents, parse_amount_to_cents
from finance.split import allocate_proportionally

LOGGER = logging.getLogger(__name__)

router = Router(name="finance")
HISTORY_PAGE_SIZE = 5


@router.message(Command("whoami"))
async def cmd_whoami(message: Message, store: Store, actor: Actor) -> None:
    member = await store.get_member(actor.chat_id, actor.user_id)
    await message.answer(
        whoami_card(actor.display_name, actor.user_id, actor.username, member)
    )


@router.message(Command("paid"))
async def cmd_paid(
    message: Message,
    store: Store,
    actor: Actor,
    settings,
) -> None:
    payload = command_payload(message)
    if not payload:
        await message.answer("Usage: /paid <amount> [note], for example /paid 24.50 lunch")
        return
    parts = payload.split(maxsplit=1)
    try:
        amount_cents = parse_amount_to_cents(parts[0])
    except MoneyError:
        await message.answer("Amount must be a positive number, for example 24.50.")
        return
    if amount_cents <= 0:
        await message.answer("Amount must be greater than zero.")
        return
    note = " ".join(parts[1].split()) if len(parts) > 1 else "Group expense"
    note = note[:120] or "Group expense"
    members = await store.list_members(actor.chat_id)
    if not members:
        await message.answer("No registered chat members yet.")
        return
    shares = allocate_proportionally(amount_cents, [1] * len(members))
    expense = await store.create_expense(
        chat_id=actor.chat_id,
        payer_user_id=actor.user_id,
        amount_cents=amount_cents,
        currency=settings.default_currency,
        note=note,
        category=classify(note),
        spent_on=utc_today(),
        shares=[
            (member.user_id, share)
            for member, share in zip(members, shares, strict=True)
            if share > 0
        ],
    )
    payer_name = message.from_user.full_name if message.from_user else "you"
    await message.answer(
        f"<b>Expense recorded</b>\n"
        f"{format_cents(amount_cents, settings.default_currency)} paid by "
        f"{html.escape(payer_name)}.\n"
        f"Note: {html.escape(note)}\n"
        f"Split equally across {len(members)} member(s)."
    )
    month = current_month()
    try:
        await notify_budget_threshold(
            store,
            chat_id=actor.chat_id,
            category=expense.category,
            month=month,
            currency=expense.currency,
            notify=message.answer,
        )
    except Exception:
        LOGGER.exception("budget_notify_failed", extra={"expense_id": expense.id})


@router.message(Command("balance"))
async def cmd_balance(message: Message, store: Store, actor: Actor, settings) -> None:
    rows = await store.balance_rows(actor.chat_id, settings.default_currency)
    await message.answer(balance_card(actor.chat_title, settings.default_currency, rows))


@router.message(Command("settle"))
async def cmd_settle(message: Message, store: Store, actor: Actor, settings) -> None:
    rows = await store.balance_rows(actor.chat_id, settings.default_currency)
    try:
        plan = simplify_debts({row.user_id: row.net_cents for row in rows})
    except BalanceError as exc:
        await message.answer(f"The ledger cannot be simplified: {exc}")
        return
    await store.replace_pending_settlements(
        actor.chat_id,
        transfers=[
            (transfer.from_user_id, transfer.to_user_id, transfer.amount_cents)
            for transfer in plan.transfers
        ],
        currency=settings.default_currency,
    )
    settlements = await store.list_settlements(actor.chat_id, status="pending")
    settlements.sort(key=lambda item: item.id)
    text = settle_card(
        actor.chat_title,
        settings.default_currency,
        settlements,
        exact=plan.exact,
        original_count=plan.original_balance_count,
        simplified_count=plan.simplified_count,
    )
    await message.answer(
        text,
        reply_markup=settle_keyboard(settlements, actor.user_id),
    )


@router.callback_query(SettlementCB.filter(F.action == "paid"))
async def cb_mark_settlement_paid(
    callback: CallbackQuery,
    callback_data: SettlementCB,
    store: Store,
    actor: Actor,
) -> None:
    settlement = await store.get_settlement(callback_data.settlement_id)
    if settlement is None or settlement.chat_id != actor.chat_id:
        await callback.answer("Settlement not found in this chat.", show_alert=True)
        return
    try:
        paid, changed = await store.mark_settlement_paid(
            settlement.id,
            chat_id=actor.chat_id,
            actor_user_id=actor.user_id,
        )
    except StorePermissionError:
        await callback.answer("Only the two parties can mark this transfer paid.", show_alert=True)
        return
    except (ConflictError, NotFoundError):
        await callback.answer("This transfer is no longer pending.", show_alert=True)
        return
    if not changed:
        await callback.answer("This transfer is already marked paid.")
        return
    await callback.answer("Payment recorded.")
    payer = html.escape(paid.from_display_name or str(paid.from_user_id))
    payee = html.escape(paid.to_display_name or str(paid.to_user_id))
    await edit_or_send(
        callback,
        f"<b>Payment recorded</b>\n"
        f"{payer} paid {payee} "
        f"{format_cents(paid.amount_cents, paid.currency)}.\n"
        "Use /balance to see the updated net positions.",
    )


async def _send_history(message: Message, store: Store, actor: Actor, page: int) -> None:
    total = await store.count_receipts(actor.chat_id)
    page_count = max(1, math.ceil(total / HISTORY_PAGE_SIZE))
    page = max(0, min(page, page_count - 1))
    receipts = await store.list_receipts(
        actor.chat_id,
        limit=HISTORY_PAGE_SIZE,
        offset=page * HISTORY_PAGE_SIZE,
    )
    await message.answer(
        history_card(
            actor.chat_title,
            receipts,
            page=page,
            page_count=page_count,
            total=total,
        ),
        reply_markup=history_keyboard(page, page_count),
    )


@router.message(Command("history"))
async def cmd_history(message: Message, store: Store, actor: Actor) -> None:
    payload = command_payload(message)
    page = 0
    if payload:
        try:
            page = max(0, int(payload.split()[0]))
        except ValueError:
            await message.answer("Usage: /history [page]")
            return
    await _send_history(message, store, actor, page)


@router.callback_query(HistoryCB.filter(F.action == "page"))
async def cb_history(
    callback: CallbackQuery,
    callback_data: HistoryCB,
    store: Store,
    actor: Actor,
) -> None:
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    total = await store.count_receipts(actor.chat_id)
    page_count = max(1, math.ceil(total / HISTORY_PAGE_SIZE))
    page = max(0, min(callback_data.page, page_count - 1))
    receipts = await store.list_receipts(
        actor.chat_id,
        limit=HISTORY_PAGE_SIZE,
        offset=page * HISTORY_PAGE_SIZE,
    )
    await edit_or_send(
        callback,
        history_card(
            actor.chat_title,
            receipts,
            page=page,
            page_count=page_count,
            total=total,
        ),
        reply_markup=history_keyboard(page, page_count),
    )
