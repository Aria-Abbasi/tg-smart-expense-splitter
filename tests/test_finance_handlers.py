"""Balance, settlement, history, budget, report, and export handler tests."""

from __future__ import annotations

from datetime import UTC, datetime

from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from bot.keyboards import HistoryCB, ReceiptCB, SettlementCB
from db.models import AllocationInput
from db.store import Store
from tests.conftest import (
    callback_answers,
    callback_update,
    edited_texts,
    message_update,
    seed_group,
    seed_receipt,
    sent_requests,
    sent_texts,
)


async def _finalize_receipt(store: Store, receipt) -> None:
    participants = await store.list_participants(receipt.id)
    owner = next(item for item in participants if item.user_id == 1)
    for item in await store.get_receipt_items(receipt.id):
        await store.set_share(
            receipt_id=receipt.id,
            item_id=item.id,
            participant_id=owner.id,
            selected=True,
        )
    allocation = AllocationInput(
        participant_id=owner.id,
        subtotal_cents=receipt.subtotal_cents,
        tax_cents=receipt.tax_cents,
        tip_cents=receipt.tip_cents,
        total_cents=receipt.total_cents,
    )
    await store.replace_allocations(receipt.id, [allocation])
    await store.finalize_receipt(receipt.id, -1001, [allocation])


async def test_whoami_and_help(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(bot, message_update("/whoami", user_id=1))
    assert "Telegram user ID" in sent_texts(bot.session)[-1]
    await dispatcher.feed_update(bot, message_update("/help", user_id=1))
    assert "/export xlsx|csv" in sent_texts(bot.session)[-1]


async def test_paid_records_equal_expense_and_splits(store: Store, dispatcher_factory) -> None:
    await seed_group(store, ((1, "Aria"), (2, "Sam")))
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(bot, message_update("/paid 10.00 dinner", user_id=1))
    expenses = await store.list_expenses(-1001)
    assert len(expenses) == 1
    expense = expenses[0]
    assert expense.amount_cents == 1000
    assert expense.category == "dining"
    shares = {share.user_id: share.amount_cents for share in expense.shares}
    assert shares == {1: 500, 2: 500}
    assert "Expense recorded" in sent_texts(bot.session)[-1]


async def test_paid_budget_warning(store: Store, dispatcher_factory) -> None:
    await seed_group(store, ((1, "Aria"), (2, "Sam")))
    await store.upsert_budget(-1001, "dining", 1000)
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(bot, message_update("/paid 9.00 dinner", user_id=1))
    assert any("Budget alert" in text for text in sent_texts(bot.session))
    month = datetime.now(UTC).strftime("%Y-%m")
    spent = await store.monthly_spend(-1001, month, "USD", category="dining")
    assert spent == 900


async def test_balance_and_settlement_flow(store: Store, dispatcher_factory) -> None:
    await seed_group(store, ((1, "Aria"), (2, "Sam")))
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(bot, message_update("/paid 10.00 dinner", user_id=1))
    await dispatcher.feed_update(bot, message_update("/balance", user_id=1))
    balance_text = sent_texts(bot.session)[-1]
    assert "Aria" in balance_text and "Sam" in balance_text
    assert "+$5.00" in balance_text and "-$5.00" in balance_text
    await dispatcher.feed_update(bot, message_update("/settle", user_id=1))
    settle_text = sent_texts(bot.session)[-1]
    assert "Sam pays Aria" in settle_text
    assert "Plan: 2 balance(s) reduced to 1 transfer(s)." in settle_text
    pending = await store.list_settlements(-1001, status="pending")
    assert len(pending) == 1
    settle_message = sent_requests(bot.session, "SendMessage")[-1]
    assert settle_message.reply_markup is not None
    await dispatcher.feed_update(
        bot,
        callback_update(
            SettlementCB(action="paid", settlement_id=pending[0].id).pack(),
            user_id=2,
            update_id=20,
        ),
    )
    assert await store.balance_rows(-1001, "USD") == []
    assert "Payment recorded" in edited_texts(bot.session)[-1]
    await dispatcher.feed_update(
        bot,
        callback_update(
            SettlementCB(action="paid", settlement_id=pending[0].id).pack(),
            user_id=2,
            update_id=21,
        ),
    )
    assert "already marked paid" in (callback_answers(bot.session)[-1].text or "").lower()


async def test_third_party_cannot_mark_settlement(store: Store, dispatcher_factory) -> None:
    await seed_group(store, ((1, "Aria"), (2, "Sam")))
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(bot, message_update("/paid 10.00 dinner", user_id=1))
    await dispatcher.feed_update(bot, message_update("/settle", user_id=1))
    pending = (await store.list_settlements(-1001, status="pending"))[0]
    await dispatcher.feed_update(
        bot,
        callback_update(
            SettlementCB(action="paid", settlement_id=pending.id).pack(),
            user_id=3,
            update_id=22,
        ),
    )
    assert "parties" in (callback_answers(bot.session)[-1].text or "").lower()
    assert await store.get_settlement(pending.id) is not None


async def test_history_pagination(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    for _ in range(7):
        await seed_receipt(store)
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(bot, message_update("/history", user_id=1))
    first = sent_texts(bot.session)[-1]
    assert "Page 1 of 2" in first and "7 receipt(s)" in first
    await dispatcher.feed_update(
        bot,
        callback_update(HistoryCB(action="page", page=1).pack(), user_id=1, update_id=30),
    )
    second = edited_texts(bot.session)[-1]
    assert "Page 2 of 2" in second


async def test_budget_set_list_and_off(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(bot, message_update("/budget dining 40", user_id=1))
    assert "Budget saved" in sent_texts(bot.session)[-1]
    await dispatcher.feed_update(bot, message_update("/budget", user_id=1))
    assert "Dining" in sent_texts(bot.session)[-1]
    await dispatcher.feed_update(bot, message_update("/budget dining off", user_id=1))
    assert "removed" in sent_texts(bot.session)[-1]
    assert await store.list_budgets(-1001) == []


async def test_report_command(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    await _finalize_receipt(store, receipt)
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(bot, message_update("/report 2024-02", user_id=1))
    text = sent_texts(bot.session)[-1]
    assert "Report: February 2024" in text
    assert "Dining" in text
    request = sent_requests(bot.session, "SendMessage")[-1]
    assert request.reply_markup is not None


async def test_export_command_and_job(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    await _finalize_receipt(store, receipt)
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(bot, message_update("/export xlsx 2024-02", user_id=1))
    documents = sent_requests(bot.session, "SendDocument")
    assert len(documents) == 1
    assert documents[0].document.filename.endswith(".xlsx")
    jobs = await store.list_export_jobs(-1001)
    assert jobs[0].status == "completed"
    assert jobs[0].kind == "xlsx"


async def test_export_callback_from_report_card(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    await _finalize_receipt(store, receipt)
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(
        bot,
        callback_update(
            ReceiptCB(action="export", receipt_id=0, value="csv|2024-02").pack(),
            user_id=1,
            update_id=40,
        ),
    )
    documents = sent_requests(bot.session, "SendDocument")
    assert len(documents) == 1
    assert documents[0].document.filename.endswith(".zip")
    jobs = await store.list_export_jobs(-1001)
    assert jobs[0].kind == "csv" and jobs[0].status == "completed"
    assert jobs[0].file_name.endswith(".zip")


async def test_payment_confirmation_escapes_display_names(
    store: Store, dispatcher_factory
) -> None:
    hostile = '<a href="https://evil.example">Aria</a>'
    await seed_group(store, ((1, hostile), (2, "Sam")))
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(
        bot, message_update("/paid 10.00 dinner", user_id=1, name=hostile)
    )
    await dispatcher.feed_update(bot, message_update("/settle", user_id=1, name=hostile))
    pending = (await store.list_settlements(-1001, status="pending"))[0]
    await dispatcher.feed_update(
        bot,
        callback_update(
            SettlementCB(action="paid", settlement_id=pending.id).pack(),
            user_id=1,
            name=hostile,
            update_id=19,
        ),
    )
    text = edited_texts(bot.session)[-1]
    assert "<a href" not in text
    assert "&lt;a href=" in text


async def test_export_callback_rejects_invalid_month(
    store: Store, dispatcher_factory
) -> None:
    await seed_group(store)
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(
        bot,
        callback_update(
            ReceiptCB(action="export", receipt_id=0, value="csv|../../outside").pack(),
            user_id=1,
            update_id=41,
        ),
    )
    assert "no longer valid" in (callback_answers(bot.session)[-1].text or "").lower()
    assert sent_requests(bot.session, "SendDocument") == []


async def test_cancel_clears_state_and_cancels_draft(store: Store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(bot, message_update("/cancel", user_id=1))
    assert "cancelled" in sent_texts(bot.session)[-1].lower()
    state_key = StorageKey(bot_id=bot.id, chat_id=-1001, user_id=1)
    assert await storage.get_state(key=state_key) is None


async def test_paid_escapes_user_supplied_html(store: Store, dispatcher_factory) -> None:
    await seed_group(store, ((1, "<b>Aria</b>"), (2, "Sam")))
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(
        bot,
        message_update(
            "/paid 5.00 <script>alert(1)</script>", user_id=1, name="<b>Aria</b>"
        ),
    )
    text = sent_texts(bot.session)[-1]
    assert "<script>" not in text
    assert "&lt;script&gt;" in text
    assert "&lt;b&gt;Aria&lt;/b&gt;" in text
