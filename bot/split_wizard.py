"""Multi-member split wizard with per-user claims and host-controlled guests."""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from dataclasses import dataclass

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.handlers.common import CommandError, command_payload, parse_receipt_id
from bot.keyboards import (
    PAGE_SIZE,
    ReceiptCB,
    WizardCB,
    members_keyboard,
    summary_keyboard,
    wizard_keyboard,
)
from bot.rendering import (
    cancelled_card,
    final_card,
    format_quantity,
    members_view,
    summary_card,
    wizard_page,
)
from bot.services import Actor, edit_or_send
from bot.states import SplitWizard
from db.models import AllocationInput, AllocationRecord, ItemRecord, ParticipantRecord, ReceiptRecord
from db.store import ConflictError, Store, StoreError, StorePermissionError
from finance.budgets import notify_budget_threshold
from finance.money import format_cents
from finance.split import SplitError, SplitItem, SplitParticipant, SplitResult, compute_split

LOGGER = logging.getLogger(__name__)

router = Router(name="split_wizard")

WIZARD_ACTIONS = {
    "page",
    "set",
    "all",
    "none",
    "me",
    "members",
    "guestadd",
    "pm",
    "mode",
    "done",
    "edit",
    "confirm",
    "cancel",
}


class WizardPermissionError(RuntimeError):
    """Raised when a wizard action is not allowed for the current actor."""


@dataclass(frozen=True, slots=True)
class WizardPage:
    text: str
    page: int
    page_count: int


def _page_count(items: list[ItemRecord]) -> int:
    return max(1, math.ceil(len(items) / PAGE_SIZE))


async def _resolve_target(
    store: Store,
    receipt: ReceiptRecord,
    actor: Actor,
    target_participant_id: int,
) -> ParticipantRecord:
    if target_participant_id:
        participant = await store.get_participant_by_id(target_participant_id)
        if participant is None or participant.receipt_id != receipt.id:
            raise WizardPermissionError("Participant not found")
        if not participant.is_guest:
            raise WizardPermissionError("Members manage their own items")
        if receipt.created_by != actor.user_id:
            raise WizardPermissionError("Only the host can assign guest items")
        return participant
    return await store.ensure_participant(receipt.id, actor.user_id, actor.display_name)


async def _page_payload(
    store: Store,
    receipt: ReceiptRecord,
    actor: Actor,
    *,
    page: int,
    target: ParticipantRecord,
) -> tuple[str, object, int]:
    items = await store.get_receipt_items(receipt.id)
    page_count = _page_count(items)
    page = max(0, min(page, page_count - 1))
    page_items = items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    share_counts = await store.share_counts(receipt.id)
    selected = await store.participant_share_ids(receipt.id, target.id)
    unassigned = sum(1 for item in items if share_counts.get(item.id, 0) == 0)
    target_id = target.id if target.is_guest else 0
    text = wizard_page(
        receipt=receipt,
        items=page_items,
        page=page,
        page_count=page_count,
        share_counts=share_counts,
        selected_item_ids=selected,
        target_participant_id=target_id,
        target_name=target.display_name,
        unassigned_count=unassigned,
        is_host=receipt.created_by == actor.user_id,
    )
    markup = wizard_keyboard(
        receipt=receipt,
        page=page,
        page_count=page_count,
        items=page_items,
        selected_item_ids=selected,
        share_counts=share_counts,
        target_participant_id=target_id,
        is_host=receipt.created_by == actor.user_id,
    )
    return text, markup, page


async def _members_payload(
    store: Store,
    receipt: ReceiptRecord,
    actor: Actor,
    *,
    page: int,
) -> tuple[str, object]:
    participants = await store.list_participants(receipt.id)
    counts = await store.participant_share_counts(receipt.id)
    text = members_view(
        receipt=receipt,
        participants=participants,
        item_counts=counts,
        page=page,
        actor_user_id=actor.user_id,
        is_host=receipt.created_by == actor.user_id,
    )
    markup = members_keyboard(
        receipt=receipt,
        participants=participants,
        page=page,
        is_host=receipt.created_by == actor.user_id,
    )
    return text, markup


async def _summary_payload(
    store: Store, receipt: ReceiptRecord
) -> tuple[str, list[AllocationRecord]]:
    """Build the per-participant summary with the items each person claimed."""

    allocations = await store.list_allocations(receipt.id)
    items = await store.get_receipt_items(receipt.id)
    shares = await store.list_shares(receipt.id)
    item_by_id = {item.id: item for item in items}
    labels: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for share in shares:
        item = item_by_id.get(share.item_id)
        if item is None:
            continue
        label = (
            f"{format_quantity(item.quantity_milli)}x {item.name} "
            f"({format_cents(item.total_cents, receipt.currency)})"
        )
        labels[share.participant_id].append((item.position, label))
    ordered = {
        participant_id: [label for _, label in sorted(entries)]
        for participant_id, entries in labels.items()
    }
    return summary_card(receipt, allocations, items_by_participant=ordered), allocations


async def _notify_budget_for_receipt(
    callback: CallbackQuery,
    store: Store,
    actor: Actor,
    receipt: ReceiptRecord,
    settings,
) -> None:
    if receipt.currency != settings.default_currency:
        return

    async def notify(text: str) -> None:
        if isinstance(callback.message, Message):
            await callback.message.answer(text)
        else:
            await callback.bot.send_message(actor.chat_id, text)

    try:
        await notify_budget_threshold(
            store,
            chat_id=receipt.chat_id,
            category=receipt.category,
            month=receipt.receipt_date.strftime("%Y-%m"),
            currency=receipt.currency,
            notify=notify,
        )
    except Exception:
        LOGGER.exception("budget_notify_failed", extra={"receipt_id": receipt.id})


async def _compute_allocations(
    store: Store, receipt: ReceiptRecord
) -> tuple[list[AllocationInput], SplitResult]:
    items = await store.get_receipt_items(receipt.id)
    participants = await store.list_participants(receipt.id)
    shares = await store.list_shares(receipt.id)
    shares_by_item: dict[int, set[int]] = defaultdict(set)
    for share in shares:
        shares_by_item[share.item_id].add(share.participant_id)
    result = compute_split(
        items=[SplitItem(item_id=item.id, name=item.name, total_cents=item.total_cents) for item in items],
        participants=[
            SplitParticipant(
                participant_id=participant.id,
                display_name=participant.display_name,
                is_guest=participant.is_guest,
            )
            for participant in participants
        ],
        shares_by_item=shares_by_item,
        tax_cents=receipt.tax_cents,
        tip_cents=receipt.tip_cents,
        total_cents=receipt.total_cents,
        mode=receipt.split_mode,
    )
    allocations = [
        AllocationInput(
            participant_id=allocation.participant_id,
            subtotal_cents=allocation.subtotal_cents,
            tax_cents=allocation.tax_cents,
            tip_cents=allocation.tip_cents,
            total_cents=allocation.total_cents,
        )
        for allocation in result.allocations
    ]
    return allocations, result


async def _load_for_callback(
    callback: CallbackQuery, store: Store, actor: Actor, receipt_id: int
) -> ReceiptRecord | None:
    receipt = await store.get_receipt_for_chat(receipt_id, actor.chat_id)
    if receipt is None:
        await callback.answer("Receipt not found in this chat.", show_alert=True)
        return None
    return receipt


async def _require_draft(callback: CallbackQuery, receipt: ReceiptRecord) -> bool:
    if receipt.status == "finalized":
        await callback.answer("This receipt is already finalized.", show_alert=True)
        return False
    if receipt.status == "cancelled":
        await callback.answer("This receipt was cancelled.", show_alert=True)
        return False
    if receipt.status != "draft":
        await callback.answer(
            "This split is ready. Press Edit assignments to change it.",
            show_alert=True,
        )
        return False
    return True


async def _require_host(callback: CallbackQuery, receipt: ReceiptRecord, actor: Actor) -> bool:
    if receipt.created_by != actor.user_id:
        await callback.answer("Only the host can do that.", show_alert=True)
        return False
    return True


async def _edit_page(
    callback: CallbackQuery,
    store: Store,
    receipt: ReceiptRecord,
    actor: Actor,
    *,
    page: int,
    target: ParticipantRecord,
) -> None:
    text, markup, _ = await _page_payload(
        store, receipt, actor, page=page, target=target
    )
    await edit_or_send(callback, text, reply_markup=markup)


@router.message(Command("split"))
async def cmd_split(
    message: Message,
    state: FSMContext,
    store: Store,
    actor: Actor,
) -> None:
    payload = command_payload(message)
    if not payload:
        await message.answer("Usage: /split <receipt_id>. Use /history to find receipt IDs.")
        return
    try:
        receipt_id = parse_receipt_id(payload)
    except CommandError as exc:
        await message.answer(str(exc))
        return
    receipt = await store.get_receipt_for_chat(receipt_id, actor.chat_id)
    if receipt is None:
        await message.answer("Receipt not found in this chat.")
        return
    if receipt.status == "cancelled":
        await message.answer(cancelled_card(receipt))
        return
    if receipt.status == "finalized":
        allocations = await store.list_allocations(receipt.id)
        expense = await store.get_expense_for_receipt(receipt.id)
        await message.answer(final_card(receipt, allocations, expense.id if expense else 0))
        return
    if receipt.status == "ready":
        card, _ = await _summary_payload(store, receipt)
        await message.answer(
            card,
            reply_markup=summary_keyboard(receipt.id, is_host=receipt.created_by == actor.user_id),
        )
        return
    target = await _resolve_target(store, receipt, actor, 0)
    await state.set_state(SplitWizard.assigning)
    await state.update_data(receipt_id=receipt.id)
    text, markup, _ = await _page_payload(store, receipt, actor, page=0, target=target)
    await message.answer(text, reply_markup=markup)


@router.callback_query(ReceiptCB.filter(F.action == "confirm"))
async def cb_start_split(
    callback: CallbackQuery,
    state: FSMContext,
    store: Store,
    actor: Actor,
    callback_data: ReceiptCB,
) -> None:
    receipt = await _load_for_callback(callback, store, actor, callback_data.receipt_id)
    if receipt is None:
        return
    if receipt.status == "cancelled":
        await callback.answer("This receipt was cancelled.", show_alert=True)
        return
    if receipt.status == "finalized":
        allocations = await store.list_allocations(receipt.id)
        expense = await store.get_expense_for_receipt(receipt.id)
        await edit_or_send(callback, final_card(receipt, allocations, expense.id if expense else 0))
        await callback.answer("Already finalized.")
        return
    if receipt.status == "ready":
        card, _ = await _summary_payload(store, receipt)
        await edit_or_send(
            callback,
            card,
            reply_markup=summary_keyboard(receipt.id, is_host=receipt.created_by == actor.user_id),
        )
        await callback.answer("Split is ready to confirm.")
        return
    items = await store.get_receipt_items(receipt.id)
    if (
        receipt.has_errors
        or not receipt.balanced
        or sum(item.total_cents for item in items) != receipt.subtotal_cents
    ):
        await callback.answer("Fix the receipt totals before choosing sharers.", show_alert=True)
        return
    target = await _resolve_target(store, receipt, actor, 0)
    await state.set_state(SplitWizard.assigning)
    await state.update_data(receipt_id=receipt.id)
    await _edit_page(callback, store, receipt, actor, page=0, target=target)
    await callback.answer()


@router.message(
    StateFilter(SplitWizard.waiting_guest_name),
    ~F.text.startswith("/"),
    F.text,
)
async def handle_guest_name(
    message: Message,
    state: FSMContext,
    store: Store,
    actor: Actor,
) -> None:
    data = await state.get_data()
    receipt_id = data.get("receipt_id")
    if not receipt_id:
        await state.clear()
        await message.answer("No split is active. Use /split <id> first.")
        return
    receipt = await store.get_receipt_for_chat(int(receipt_id), actor.chat_id)
    if receipt is None or receipt.status != "draft":
        await state.clear()
        await message.answer("That receipt is no longer editable.")
        return
    if receipt.created_by != actor.user_id:
        await state.clear()
        await message.answer("Only the host can add guests.")
        return
    name = " ".join((message.text or "").strip().split())
    if not 1 <= len(name) <= 40:
        await message.answer("Send a guest name between 1 and 40 characters.")
        return
    try:
        await store.add_guest_participant(
            receipt.id,
            display_name=name,
            added_by_user_id=actor.user_id,
        )
    except (ValueError, ConflictError, StorePermissionError) as exc:
        await message.answer(str(exc))
        return
    await state.set_state(SplitWizard.assigning)
    text, markup = await _members_payload(store, receipt, actor, page=0)
    await message.answer(text, reply_markup=markup)


@router.callback_query(WizardCB.filter())
async def on_wizard_callback(
    callback: CallbackQuery,
    callback_data: WizardCB,
    state: FSMContext,
    store: Store,
    actor: Actor,
    settings,
) -> None:
    action = callback_data.action
    if action not in WIZARD_ACTIONS:
        await callback.answer("This action is no longer available.", show_alert=True)
        return
    receipt = await _load_for_callback(callback, store, actor, callback_data.receipt_id)
    if receipt is None:
        return

    if action == "cancel":
        if not await _require_host(callback, receipt, actor):
            return
        if receipt.status == "finalized":
            await callback.answer("A finalized receipt cannot be cancelled.", show_alert=True)
            return
        try:
            cancelled = await store.cancel_receipt(receipt.id, actor.chat_id)
        except StoreError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        await state.clear()
        await edit_or_send(callback, cancelled_card(cancelled))
        await callback.answer("Split cancelled.")
        return

    if action == "confirm":
        if not await _require_host(callback, receipt, actor):
            return
        if receipt.status == "finalized":
            allocations = await store.list_allocations(receipt.id)
            expense = await store.get_expense_for_receipt(receipt.id)
            await edit_or_send(callback, final_card(receipt, allocations, expense.id if expense else 0))
            await callback.answer("Already confirmed.")
            return
        if receipt.status != "ready":
            await callback.answer("Finish the split first.", show_alert=True)
            return
        try:
            allocations, result = await _compute_allocations(store, receipt)
            finalized = await store.finalize_receipt(receipt.id, receipt.chat_id, allocations)
        except SplitError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        except (ConflictError, StoreError, ValueError) as exc:
            await callback.answer(str(exc)[:180], show_alert=True)
            return
        await state.clear()
        await _notify_budget_for_receipt(callback, store, actor, finalized.receipt, settings)
        await edit_or_send(
            callback,
            final_card(finalized.receipt, await store.list_allocations(receipt.id), finalized.expense.id),
        )
        await callback.answer("Split confirmed.")
        return

    if action == "edit":
        if not await _require_host(callback, receipt, actor):
            return
        if receipt.status == "finalized":
            await callback.answer("A finalized receipt cannot be edited.", show_alert=True)
            return
        if receipt.status == "ready":
            receipt = await store.reopen_receipt(receipt.id, receipt.chat_id)
        elif receipt.status != "draft":
            await callback.answer("This receipt cannot be edited.", show_alert=True)
            return
        target = await _resolve_target(store, receipt, actor, 0)
        await state.set_state(SplitWizard.assigning)
        await state.update_data(receipt_id=receipt.id)
        await _edit_page(callback, store, receipt, actor, page=callback_data.page, target=target)
        await callback.answer("Assignments reopened.")
        return

    if receipt.status == "finalized":
        await callback.answer("This receipt is already finalized.", show_alert=True)
        return
    if receipt.status == "cancelled":
        await callback.answer("This receipt was cancelled.", show_alert=True)
        return

    if action == "members":
        if receipt.status == "ready":
            card, _ = await _summary_payload(store, receipt)
            await edit_or_send(
                callback,
                card,
                reply_markup=summary_keyboard(receipt.id, is_host=receipt.created_by == actor.user_id),
            )
            await callback.answer("Press Edit assignments to change items.")
            return
        text, markup = await _members_payload(store, receipt, actor, page=callback_data.page)
        await edit_or_send(callback, text, reply_markup=markup)
        await callback.answer()
        return

    if action == "guestadd":
        if not await _require_host(callback, receipt, actor):
            return
        if not await _require_draft(callback, receipt):
            return
        await state.set_state(SplitWizard.waiting_guest_name)
        await state.update_data(receipt_id=receipt.id)
        await callback.answer()
        if isinstance(callback.message, Message):
            await callback.message.answer(
                "Send the guest name. The guest will be added to this receipt only."
            )
        return

    if action == "done":
        if not await _require_host(callback, receipt, actor):
            return
        if not await _require_draft(callback, receipt):
            return
        if receipt.split_mode == "items":
            counts = await store.share_counts(receipt.id)
            items = await store.get_receipt_items(receipt.id)
            unassigned = [item for item in items if counts.get(item.id, 0) == 0]
            if unassigned:
                await callback.answer(
                    f"{len(unassigned)} item(s) still need a sharer.",
                    show_alert=True,
                )
                return
        try:
            allocations, result = await _compute_allocations(store, receipt)
            await store.replace_allocations(receipt.id, allocations)
        except SplitError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        except (ConflictError, StoreError, ValueError) as exc:
            await callback.answer(str(exc)[:180], show_alert=True)
            return
        refreshed = await store.get_receipt(receipt.id)
        if refreshed is None:
            await callback.answer("Receipt not found.", show_alert=True)
            return
        await state.set_state(SplitWizard.confirming)
        await state.update_data(receipt_id=receipt.id)
        card, _ = await _summary_payload(store, refreshed)
        await edit_or_send(
            callback,
            card,
            reply_markup=summary_keyboard(receipt.id, is_host=receipt.created_by == actor.user_id),
        )
        await callback.answer("Review the split, then confirm.")
        return

    if action == "mode":
        if not await _require_host(callback, receipt, actor):
            return
        if not await _require_draft(callback, receipt):
            return
        if callback_data.value not in {"items", "equal"}:
            await callback.answer("Unknown split mode.", show_alert=True)
            return
        receipt = await store.set_receipt_split_mode(receipt.id, callback_data.value)
        target = await _resolve_target(store, receipt, actor, 0)
        await _edit_page(callback, store, receipt, actor, page=0, target=target)
        await callback.answer("Split mode updated.")
        return

    if not await _require_draft(callback, receipt):
        return

    try:
        target = await _resolve_target(store, receipt, actor, callback_data.participant_id)
    except (WizardPermissionError, StorePermissionError) as exc:
        await callback.answer(str(exc), show_alert=True)
        return

    if action == "page":
        await _edit_page(
            callback,
            store,
            receipt,
            actor,
            page=callback_data.page,
            target=target,
        )
        await callback.answer()
        return

    if action == "set":
        item = await store.get_item(callback_data.item_id)
        if item is None or item.receipt_id != receipt.id:
            await callback.answer("Item not found on this receipt.", show_alert=True)
            return
        selected = bool(callback_data.selected)
        await store.set_share(
            receipt_id=receipt.id,
            item_id=item.id,
            participant_id=target.id,
            selected=selected,
        )
        await _edit_page(
            callback,
            store,
            receipt,
            actor,
            page=callback_data.page,
            target=target,
        )
        await callback.answer("Item added." if selected else "Item removed.")
        return

    if action in {"all", "none"}:
        items = await store.get_receipt_items(receipt.id)
        selected = action == "all"
        count = await store.set_shares_bulk(
            receipt_id=receipt.id,
            participant_id=target.id,
            item_ids=[item.id for item in items],
            selected=selected,
        )
        await _edit_page(
            callback,
            store,
            receipt,
            actor,
            page=callback_data.page,
            target=target,
        )
        await callback.answer(f"{count} item(s) updated.")
        return

    if action == "me":
        self_target = await store.ensure_participant(receipt.id, actor.user_id, actor.display_name)
        items = await store.get_receipt_items(receipt.id)
        page_count = _page_count(items)
        page = max(0, min(callback_data.page, page_count - 1))
        page_items = items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
        count = await store.set_shares_bulk(
            receipt_id=receipt.id,
            participant_id=self_target.id,
            item_ids=[item.id for item in page_items],
            selected=True,
        )
        await _edit_page(
            callback,
            store,
            receipt,
            actor,
            page=page,
            target=self_target,
        )
        await callback.answer(f"Assigned {count} item(s) on this page to you.")
        return

    if action == "pm":
        if not await _require_host(callback, receipt, actor):
            return
        if not target.is_guest:
            await callback.answer("Only guest participants can be assigned by the host.", show_alert=True)
            return
        await _edit_page(
            callback,
            store,
            receipt,
            actor,
            page=callback_data.page,
            target=target,
        )
        await callback.answer("Assigning items for guest.")
        return

    await callback.answer("This action is no longer available.", show_alert=True)
