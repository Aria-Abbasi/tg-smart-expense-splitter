"""Receipt capture, OCR fallback, review cards, and total editing."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.handlers.common import (
    CommandError,
    draft_items,
    merged_reconciliation_issues,
    parse_four_amounts,
    to_receipt_issue,
)
from bot.keyboards import ReceiptCB, category_keyboard, receipt_keyboard
from bot.rendering import cancelled_card, receipt_card
from bot.services import Actor, PhotoFetchError, PhotoTooLarge, ReceiptScanner, TelegramPhotoFetcher
from bot.states import ReceiptFlow
from db.models import ItemRecord, ReceiptRecord
from db.store import Store, StoreError
from finance.categories import CATEGORIES, classify, normalize_category
from ocr.models import ReceiptDraft, ReceiptParseError
from ocr.receipt_parser import parse_receipt_text

LOGGER = logging.getLogger(__name__)

router = Router(name="receipts")
MAX_MANUAL_TEXT = 6000


def _keyboard(receipt: ReceiptRecord, items: list[ItemRecord], *, is_host: bool):
    computed_errors = sum(item.total_cents for item in items) != receipt.subtotal_cents
    return receipt_keyboard(
        receipt,
        has_errors=receipt.has_errors or computed_errors or not receipt.balanced,
        item_total_cents=sum(item.total_cents for item in items),
        is_host=is_host,
    )


def _card(receipt: ReceiptRecord, items: list[ItemRecord]) -> str:
    return receipt_card(receipt, items)


async def _persist_draft(
    store: Store,
    actor: Actor,
    draft: ReceiptDraft,
) -> ReceiptRecord:
    category = classify(draft.merchant, [item.name for item in draft.items])
    return await store.create_receipt(
        chat_id=actor.chat_id,
        created_by=actor.user_id,
        merchant=draft.merchant,
        receipt_date=draft.receipt_date,
        currency=draft.currency,
        items=draft_items(draft),
        subtotal_cents=draft.subtotal_cents,
        tax_cents=draft.tax_cents,
        tip_cents=draft.tip_cents,
        total_cents=draft.total_cents,
        category=category,
        source=draft.source,
        parse_issues=tuple(to_receipt_issue(issue) for issue in draft.issues),
        split_mode="items",
    )


async def _send_card(
    message: Message,
    receipt: ReceiptRecord,
    items: list[ItemRecord],
    *,
    edit: bool,
    is_host: bool,
) -> None:
    text = _card(receipt, items)
    markup = _keyboard(receipt, items, is_host=is_host)
    if edit:
        try:
            await message.edit_text(text, reply_markup=markup)
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
    await message.answer(text, reply_markup=markup)


async def _load_receipt(
    callback: CallbackQuery, store: Store, actor: Actor, receipt_id: int
) -> ReceiptRecord | None:
    receipt = await store.get_receipt_for_chat(receipt_id, actor.chat_id)
    if receipt is None:
        await callback.answer("Receipt not found in this chat.", show_alert=True)
        return None
    return receipt


async def _start_capture(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(ReceiptFlow.waiting_photo)
    await message.answer(
        "Send a clear photo of the receipt.\n\n"
        "If you already have the lines as text, paste them in this chat instead. "
        "I will read the merchant, date, items, tax, tip, and total."
    )


@router.message(Command("newreceipt"))
async def cmd_new_receipt(message: Message, state: FSMContext) -> None:
    await _start_capture(message, state)


@router.callback_query(ReceiptCB.filter(F.action == "new"))
async def cb_new_receipt(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        await _start_capture(callback.message, state)
    else:
        await callback.bot.send_message(callback.from_user.id, "Send /newreceipt to start a receipt.")


@router.message(StateFilter(ReceiptFlow.waiting_photo, ReceiptFlow.waiting_manual_text), F.photo)
async def handle_photo(
    message: Message,
    state: FSMContext,
    store: Store,
    actor: Actor,
    scanner: ReceiptScanner,
    photo_fetcher: TelegramPhotoFetcher,
    settings,
) -> None:
    photo = message.photo[-1] if message.photo else None
    if photo is None:
        return
    if photo.file_size and photo.file_size > settings.receipt_max_bytes:
        await message.answer("That photo is too large. Send a photo under the configured limit.")
        await state.set_state(ReceiptFlow.waiting_photo)
        return
    try:
        await message.bot.send_chat_action(actor.chat_id, "typing")
    except TelegramBadRequest:
        LOGGER.info("chat_action_failed")
    status = await message.answer("Reading the receipt image...")
    try:
        data = await photo_fetcher.fetch(message.bot, photo.file_id)
    except PhotoTooLarge:
        await state.set_state(ReceiptFlow.waiting_photo)
        await status.edit_text("That photo is too large. Send a smaller image.")
        return
    except PhotoFetchError:
        await state.set_state(ReceiptFlow.waiting_photo)
        await status.edit_text("I could not download that photo. Please send it again.")
        return

    result = await scanner.scan(data)
    if result.draft is None:
        await state.set_state(ReceiptFlow.waiting_manual_text)
        if result.error == "unreadable_image":
            text = "I could not decode that image. Send a JPEG or PNG photo, or paste the receipt lines."
        elif result.error == "ocr_empty":
            text = (
                "No readable text was found. Send a clearer, well-lit photo, "
                "or paste the receipt lines as text."
            )
        else:
            text = (
                "I could not identify the line items. Send a clearer photo, "
                "or paste the receipt lines as text."
            )
        await status.edit_text(text)
        return
    try:
        receipt = await _persist_draft(store, actor, result.draft)
    except (ValueError, StoreError):
        LOGGER.exception("receipt_persist_failed", extra={"chat_id": actor.chat_id})
        await status.edit_text("The receipt could not be saved. Please try again.")
        return
    await state.set_state(ReceiptFlow.reviewing)
    await state.update_data(receipt_id=receipt.id)
    items = await store.get_receipt_items(receipt.id)
    LOGGER.info("receipt_created", extra={"receipt_id": receipt.id})
    await _send_card(status, receipt, items, edit=True, is_host=True)


@router.message(
    StateFilter(ReceiptFlow.waiting_photo, ReceiptFlow.waiting_manual_text),
    ~F.text.startswith("/"),
    F.text,
)
async def handle_manual_text(
    message: Message,
    state: FSMContext,
    store: Store,
    actor: Actor,
    settings,
) -> None:
    text = (message.text or "").strip()
    if not text:
        await message.answer("Paste the receipt lines as text, or send a photo.")
        return
    if len(text) > MAX_MANUAL_TEXT:
        await message.answer("That text is too long. Paste one receipt at a time.")
        return
    try:
        draft = parse_receipt_text(
            text,
            default_currency=settings.default_currency,
            source="manual_text",
        )
    except ReceiptParseError:
        await message.answer(
            "I could not read that receipt. Keep one item per line and include "
            "Subtotal, Tax, Tip, and Total lines."
        )
        return
    try:
        receipt = await _persist_draft(store, actor, draft)
    except (ValueError, StoreError):
        LOGGER.exception("receipt_persist_failed", extra={"chat_id": actor.chat_id})
        await message.answer("The receipt could not be saved. Please try again.")
        return
    await state.set_state(ReceiptFlow.reviewing)
    await state.update_data(receipt_id=receipt.id)
    items = await store.get_receipt_items(receipt.id)
    await _send_card(message, receipt, items, edit=False, is_host=True)


async def _apply_recalc(
    store: Store,
    receipt: ReceiptRecord,
    items: list[ItemRecord],
) -> ReceiptRecord:
    subtotal = sum(item.total_cents for item in items)
    total = subtotal + receipt.tax_cents + receipt.tip_cents
    issues = merged_reconciliation_issues(
        receipt,
        item_total_cents=subtotal,
        subtotal_cents=subtotal,
        tax_cents=receipt.tax_cents,
        tip_cents=receipt.tip_cents,
        total_cents=total,
    )
    return await store.update_receipt_totals(
        receipt.id,
        subtotal_cents=subtotal,
        tax_cents=receipt.tax_cents,
        tip_cents=receipt.tip_cents,
        total_cents=total,
        parse_issues=issues,
    )


@router.message(StateFilter(ReceiptFlow.editing_totals), ~F.text.startswith("/"), F.text)
async def handle_totals_text(
    message: Message,
    state: FSMContext,
    store: Store,
    actor: Actor,
) -> None:
    data = await state.get_data()
    receipt_id = data.get("receipt_id")
    if not receipt_id:
        await state.clear()
        await message.answer("No receipt is being edited. Use /newreceipt to start again.")
        return
    receipt = await store.get_receipt_for_chat(int(receipt_id), actor.chat_id)
    if receipt is None:
        await state.clear()
        await message.answer("That receipt is no longer available.")
        return
    if receipt.created_by != actor.user_id:
        await state.clear()
        await message.answer("Only the person who added the receipt can edit its totals.")
        return
    items = await store.get_receipt_items(receipt.id)
    text = (message.text or "").strip()
    if text.lower() in {"auto", "use items", "item totals"}:
        updated = await _apply_recalc(store, receipt, items)
        await state.set_state(ReceiptFlow.reviewing)
        await _send_card(message, updated, items, edit=False, is_host=True)
        return
    try:
        subtotal, tax, tip, total = parse_four_amounts(text)
    except CommandError as exc:
        await message.answer(
            f"{exc}. Example: 24.75 2.23 4.00 30.98, or send auto to use item totals."
        )
        return
    item_sum = sum(item.total_cents for item in items)
    issues = merged_reconciliation_issues(
        receipt,
        item_total_cents=item_sum,
        subtotal_cents=subtotal,
        tax_cents=tax,
        tip_cents=tip,
        total_cents=total,
    )
    updated = await store.update_receipt_totals(
        receipt.id,
        subtotal_cents=subtotal,
        tax_cents=tax,
        tip_cents=tip,
        total_cents=total,
        parse_issues=issues,
    )
    await state.set_state(ReceiptFlow.reviewing)
    await _send_card(message, updated, items, edit=False, is_host=True)


@router.callback_query(ReceiptCB.filter(F.action == "open"))
async def cb_open(
    callback: CallbackQuery,
    store: Store,
    actor: Actor,
    callback_data: ReceiptCB,
) -> None:
    receipt = await _load_receipt(callback, store, actor, callback_data.receipt_id)
    if receipt is None:
        return
    await callback.answer()
    items = await store.get_receipt_items(receipt.id)
    if isinstance(callback.message, Message):
        await _send_card(
            callback.message,
            receipt,
            items,
            edit=True,
            is_host=receipt.created_by == actor.user_id,
        )


@router.callback_query(ReceiptCB.filter(F.action == "recalc"))
async def cb_recalc(
    callback: CallbackQuery,
    store: Store,
    actor: Actor,
    callback_data: ReceiptCB,
) -> None:
    receipt = await _load_receipt(callback, store, actor, callback_data.receipt_id)
    if receipt is None:
        return
    if receipt.created_by != actor.user_id:
        await callback.answer("Only the host can change receipt totals.", show_alert=True)
        return
    if receipt.status != "draft":
        await callback.answer("This receipt can no longer be edited.", show_alert=True)
        return
    items = await store.get_receipt_items(receipt.id)
    updated = await _apply_recalc(store, receipt, items)
    await callback.answer("Using the sum of line items.")
    if isinstance(callback.message, Message):
        await _send_card(
            callback.message,
            updated,
            items,
            edit=True,
            is_host=True,
        )


@router.callback_query(ReceiptCB.filter(F.action == "edit"))
async def cb_edit(
    callback: CallbackQuery,
    state: FSMContext,
    store: Store,
    actor: Actor,
    callback_data: ReceiptCB,
) -> None:
    receipt = await _load_receipt(callback, store, actor, callback_data.receipt_id)
    if receipt is None:
        return
    if receipt.created_by != actor.user_id:
        await callback.answer("Only the host can edit receipt totals.", show_alert=True)
        return
    if receipt.status != "draft":
        await callback.answer("This receipt can no longer be edited.", show_alert=True)
        return
    await state.set_state(ReceiptFlow.editing_totals)
    await state.update_data(receipt_id=receipt.id)
    await callback.answer()
    if isinstance(callback.message, Message):
        await callback.message.answer(
            "Send four amounts separated by spaces: subtotal tax tip total. "
            "Example: 24.75 2.23 4.00 30.98.\n"
            "Send auto to use the item total as the subtotal and rebuild the total."
        )


@router.callback_query(ReceiptCB.filter(F.action == "cat"))
async def cb_category(
    callback: CallbackQuery,
    store: Store,
    actor: Actor,
    callback_data: ReceiptCB,
) -> None:
    receipt = await _load_receipt(callback, store, actor, callback_data.receipt_id)
    if receipt is None:
        return
    if receipt.created_by != actor.user_id:
        await callback.answer("Only the host can change the category.", show_alert=True)
        return
    if receipt.status != "draft":
        await callback.answer("This receipt can no longer be edited.", show_alert=True)
        return
    await callback.answer()
    if isinstance(callback.message, Message):
        text = f"Choose a category for receipt #{receipt.id}."
        markup = category_keyboard(receipt.id)
        try:
            await callback.message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest:
            await callback.message.answer(text, reply_markup=markup)


@router.callback_query(ReceiptCB.filter(F.action == "setcat"))
async def cb_set_category(
    callback: CallbackQuery,
    store: Store,
    actor: Actor,
    callback_data: ReceiptCB,
) -> None:
    receipt = await _load_receipt(callback, store, actor, callback_data.receipt_id)
    if receipt is None:
        return
    if receipt.created_by != actor.user_id:
        await callback.answer("Only the host can change the category.", show_alert=True)
        return
    if receipt.status != "draft":
        await callback.answer("This receipt can no longer be edited.", show_alert=True)
        return
    category = normalize_category(callback_data.value)
    if category is None or category not in CATEGORIES:
        await callback.answer("Unknown category.", show_alert=True)
        return
    updated = await store.set_receipt_category(receipt.id, category)
    await callback.answer("Category updated.")
    if isinstance(callback.message, Message):
        items = await store.get_receipt_items(updated.id)
        await _send_card(
            callback.message,
            updated,
            items,
            edit=True,
            is_host=True,
        )


@router.callback_query(ReceiptCB.filter(F.action == "cancel"))
async def cb_cancel(
    callback: CallbackQuery,
    state: FSMContext,
    store: Store,
    actor: Actor,
    callback_data: ReceiptCB,
) -> None:
    receipt = await _load_receipt(callback, store, actor, callback_data.receipt_id)
    if receipt is None:
        return
    if receipt.created_by != actor.user_id:
        await callback.answer("Only the host can cancel this receipt.", show_alert=True)
        return
    try:
        cancelled = await store.cancel_receipt(receipt.id, actor.chat_id)
    except StoreError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await state.clear()
    await callback.answer("Receipt cancelled.")
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(cancelled_card(cancelled))
        except TelegramBadRequest:
            pass
