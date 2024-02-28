"""End-to-end receipt handler tests using real aiogram updates."""

from __future__ import annotations

from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from bot.keyboards import ReceiptCB
from bot.services import PhotoFetchError, PhotoTooLarge, ScanResult
from bot.states import ReceiptFlow
from db.models import ReceiptIssue
from tests.conftest import (
    FakeFetcher,
    FakeScanner,
    callback_update,
    edited_texts,
    message_update,
    read_fixture,
    seed_group,
    seed_receipt,
    sent_requests,
    sent_texts,
    stub_draft,
)


def _state_key(bot, chat_id: int = -1001, user_id: int = 1) -> StorageKey:
    return StorageKey(bot_id=bot.id, chat_id=chat_id, user_id=user_id)


def _edit_text(session) -> str:
    texts = edited_texts(session)
    return texts[-1] if texts else ""


async def test_new_receipt_command_enters_photo_state(store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    assert await storage.get_state(key=_state_key(bot)) == ReceiptFlow.waiting_photo.state
    assert "Send a clear photo" in sent_texts(bot.session)[0]


async def test_photo_flow_creates_receipt_and_card(store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    scanner = FakeScanner(ScanResult(draft=stub_draft()))
    fetcher = FakeFetcher(b"image-data")
    bot, dispatcher = dispatcher_factory(scanner=scanner, fetcher=fetcher, storage=storage)
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(bot, message_update(None, user_id=1, photo=True, update_id=3))
    assert scanner.calls == [b"image-data"]
    assert fetcher.calls == ["large-file"]
    assert await store.count_receipts(-1001) == 1
    receipt = (await store.list_receipts(-1001))[0]
    assert receipt.merchant == "Blue Bottle Coffee"
    items = await store.get_receipt_items(receipt.id)
    assert len(items) == 3
    assert "Receipt #" + str(receipt.id) in _edit_text(bot.session)
    assert await storage.get_state(key=_state_key(bot)) == ReceiptFlow.reviewing.state
    edit = sent_requests(bot.session, "EditMessageText")[-1]
    assert edit.reply_markup is not None
    callbacks = [button.callback_data for row in edit.reply_markup.inline_keyboard for button in row]
    assert any(item.startswith("rc:confirm:") for item in callbacks)


async def test_ocr_failure_falls_back_to_manual_text(store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    scanner = FakeScanner(ScanResult(error="ocr_empty"))
    bot, dispatcher = dispatcher_factory(scanner=scanner, storage=storage)
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(bot, message_update(None, user_id=1, photo=True, update_id=3))
    assert await storage.get_state(key=_state_key(bot)) == ReceiptFlow.waiting_manual_text.state
    assert "paste the receipt lines" in _edit_text(bot.session).lower()
    await dispatcher.feed_update(
        bot,
        message_update(read_fixture("receipt_cafe.txt"), user_id=1, update_id=4),
    )
    assert await store.count_receipts(-1001) == 1
    assert await storage.get_state(key=_state_key(bot)) == ReceiptFlow.reviewing.state


async def test_command_while_capturing_runs_the_command(store, dispatcher_factory) -> None:
    await seed_group(store)
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(bot, message_update("/balance", user_id=1, update_id=3))
    assert "Balances" in sent_texts(bot.session)[-1]
    assert await store.count_receipts(-1001) == 0
    assert await storage.get_state(key=_state_key(bot)) == ReceiptFlow.waiting_photo.state


async def test_invalid_manual_text_stays_in_capture(store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(
        bot,
        message_update("this is not a receipt", user_id=1, update_id=3),
    )
    assert await store.count_receipts(-1001) == 0
    assert sent_texts(bot.session)[-1].startswith("I could not read that receipt")


async def test_photo_download_failure_asks_to_retry(store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(
        fetcher=FakeFetcher(error=PhotoFetchError("nope")),
        storage=storage,
    )
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(bot, message_update(None, user_id=1, photo=True, update_id=3))
    assert "could not download" in _edit_text(bot.session).lower()
    assert await storage.get_state(key=_state_key(bot)) == ReceiptFlow.waiting_photo.state


async def test_photo_too_large_asks_for_smaller_photo(store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(
        fetcher=FakeFetcher(error=PhotoTooLarge("too big")),
        storage=storage,
    )
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(bot, message_update(None, user_id=1, photo=True, update_id=3))
    assert "too large" in _edit_text(bot.session).lower()
    assert await store.count_receipts(-1001) == 0


async def test_edit_totals_flow_persists_values(store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(bot, message_update(None, user_id=1, photo=True, update_id=3))
    receipt = (await store.list_receipts(-1001))[0]
    await dispatcher.feed_update(
        bot,
        callback_update(
            ReceiptCB(action="edit", receipt_id=receipt.id).pack(),
            user_id=1,
            update_id=4,
        ),
    )
    assert await storage.get_state(key=_state_key(bot)) == ReceiptFlow.editing_totals.state
    await dispatcher.feed_update(
        bot,
        message_update("24.75 2.50 4.00 31.25", user_id=1, update_id=5),
    )
    updated = await store.get_receipt(receipt.id)
    assert updated is not None
    assert (updated.subtotal_cents, updated.tax_cents, updated.tip_cents, updated.total_cents) == (
        2475,
        250,
        400,
        3125,
    )
    assert updated.has_errors is False


async def test_recalc_uses_item_total(store, dispatcher_factory) -> None:
    from datetime import date

    from db.models import ItemInput

    await store.register_activity(
        chat_id=-1001,
        chat_type="supergroup",
        chat_title="Test Group",
        user_id=1,
        username="aria",
        display_name="Aria",
    )
    receipt = await store.create_receipt(
        chat_id=-1001,
        created_by=1,
        merchant="Corner Store",
        receipt_date=date(2024, 2, 3),
        currency="USD",
        items=[ItemInput("Milk", 1000, 575, 575)],
        subtotal_cents=575,
        tax_cents=50,
        tip_cents=0,
        total_cents=650,
        category="groceries",
        source="ocr",
        parse_issues=(ReceiptIssue("TOTAL_MISMATCH", "mismatch", "error"),),
    )
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await dispatcher.feed_update(
        bot,
        callback_update(
            ReceiptCB(action="recalc", receipt_id=receipt.id).pack(),
            user_id=1,
            update_id=4,
        ),
    )
    updated = await store.get_receipt(receipt.id)
    assert updated is not None
    assert updated.total_cents == 625
    assert updated.has_errors is False


async def test_category_picker_updates_receipt(store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(bot, message_update(None, user_id=1, photo=True, update_id=3))
    receipt = (await store.list_receipts(-1001))[0]
    await dispatcher.feed_update(
        bot,
        callback_update(
            ReceiptCB(action="setcat", receipt_id=receipt.id, value="travel").pack(),
            user_id=1,
            update_id=4,
        ),
    )
    updated = await store.get_receipt(receipt.id)
    assert updated is not None and updated.category == "travel"


async def test_cancel_callback_cancels_draft(store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(bot, message_update(None, user_id=1, photo=True, update_id=3))
    receipt = (await store.list_receipts(-1001))[0]
    await dispatcher.feed_update(
        bot,
        callback_update(
            ReceiptCB(action="cancel", receipt_id=receipt.id).pack(),
            user_id=1,
            update_id=4,
        ),
    )
    updated = await store.get_receipt(receipt.id)
    assert updated is not None and updated.status == "cancelled"


async def test_cancel_callback_escapes_merchant_html(store, dispatcher_factory) -> None:
    await seed_group(store)
    merchant = '<a href="https://evil.example">Shop</a>'
    receipt = await seed_receipt(store, merchant=merchant)
    bot, dispatcher = dispatcher_factory()
    await dispatcher.feed_update(
        bot,
        callback_update(
            ReceiptCB(action="cancel", receipt_id=receipt.id).pack(),
            user_id=1,
            update_id=5,
        ),
    )
    text = edited_texts(bot.session)[-1]
    assert "<a href" not in text
    assert "&lt;a href=" in text


async def test_open_callback_renders_card(store, dispatcher_factory) -> None:
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await dispatcher.feed_update(bot, message_update("/newreceipt", user_id=1))
    await dispatcher.feed_update(bot, message_update(None, user_id=1, photo=True, update_id=3))
    receipt = (await store.list_receipts(-1001))[0]
    before = len(edited_texts(bot.session))
    await dispatcher.feed_update(
        bot,
        callback_update(
            ReceiptCB(action="open", receipt_id=receipt.id).pack(),
            user_id=1,
            update_id=4,
        ),
    )
    assert len(edited_texts(bot.session)) == before + 1
    assert "Receipt #" + str(receipt.id) in edited_texts(bot.session)[-1]
