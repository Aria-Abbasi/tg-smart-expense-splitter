"""Split wizard callback, pagination, guest, and confirmation tests."""

from __future__ import annotations

from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from bot.keyboards import WizardCB
from bot.states import SplitWizard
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

COUNTER = 100


def wc(
    action: str,
    receipt_id: int,
    *,
    page: int = 0,
    item_id: int = 0,
    participant_id: int = 0,
    selected: int = 0,
    value: str = "",
) -> str:
    return WizardCB(
        action=action,
        receipt_id=receipt_id,
        page=page,
        item_id=item_id,
        participant_id=participant_id,
        selected=selected,
        value=value,
    ).pack()


async def _feed(bot, dispatcher, update) -> None:
    global COUNTER
    COUNTER += 1
    await dispatcher.feed_update(bot, update)


def _key(bot, chat_id: int = -1001, user_id: int = 1) -> StorageKey:
    return StorageKey(bot_id=bot.id, chat_id=chat_id, user_id=user_id)


async def _start(store: Store, bot, dispatcher, receipt_id: int, user_id: int = 1) -> None:
    await dispatcher.feed_update(
        bot,
        message_update(f"/split {receipt_id}", user_id=user_id, update_id=COUNTER + 1),
    )


async def _assign(
    bot, dispatcher, receipt_id: int, item_id: int, user_id: int, selected: int = 1
) -> None:
    await _feed(
        bot,
        dispatcher,
        callback_update(
            wc("set", receipt_id, page=0, item_id=item_id, selected=selected),
            user_id=user_id,
        ),
    )


async def test_split_command_opens_first_page(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await _start(store, bot, dispatcher, receipt.id)
    assert await storage.get_state(key=_key(bot)) == SplitWizard.assigning.state
    text = sent_texts(bot.session)[-1]
    assert "Choose your items" in text
    assert "Page 1 of 1" in text
    assert "Latte" in text


async def test_full_multiuser_split_and_duplicate_confirmation(
    store: Store, dispatcher_factory
) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    items = await store.get_receipt_items(receipt.id)
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await _start(store, bot, dispatcher, receipt.id)
    await _assign(bot, dispatcher, receipt.id, items[0].id, user_id=1)
    await _assign(bot, dispatcher, receipt.id, items[1].id, user_id=2)
    await _assign(bot, dispatcher, receipt.id, items[2].id, user_id=3)
    shares = await store.list_shares(receipt.id)
    assert len(shares) == 3
    await _feed(bot, dispatcher, callback_update(wc("done", receipt.id), user_id=1))
    ready = await store.get_receipt(receipt.id)
    assert ready is not None and ready.status == "ready"
    allocations = await store.list_allocations(receipt.id)
    assert len(allocations) == 3
    assert sum(item.total_cents for item in allocations) == 3098
    assert "Split summary" in edited_texts(bot.session)[-1]
    assert await storage.get_state(key=_key(bot)) == SplitWizard.confirming.state
    await _feed(bot, dispatcher, callback_update(wc("confirm", receipt.id), user_id=1))
    finalized = await store.get_receipt(receipt.id)
    assert finalized is not None and finalized.status == "finalized"
    expense = await store.get_expense_for_receipt(receipt.id)
    assert expense is not None and expense.amount_cents == 3098
    first_expense_id = expense.id
    await _feed(bot, dispatcher, callback_update(wc("confirm", receipt.id), user_id=1))
    duplicate = await store.get_expense_for_receipt(receipt.id)
    assert duplicate is not None and duplicate.id == first_expense_id
    assert len(await store.list_expenses(-1001)) == 1


async def test_non_host_cannot_finish_or_confirm(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    bot, dispatcher = dispatcher_factory()
    await _start(store, bot, dispatcher, receipt.id, user_id=1)
    await _start(store, bot, dispatcher, receipt.id, user_id=2)
    markup = sent_requests(bot.session, "SendMessage")[-1].reply_markup
    labels = [button.text for row in markup.inline_keyboard for button in row]
    assert "Finish split" not in labels
    assert "Mode: equal" not in labels
    assert "Cancel" not in labels
    await _feed(
        bot,
        dispatcher,
        callback_update(wc("done", receipt.id), user_id=2),
    )
    assert (await store.get_receipt(receipt.id)).status == "draft"
    await _feed(
        bot,
        dispatcher,
        callback_update(wc("confirm", receipt.id), user_id=2),
    )
    assert (await store.get_receipt(receipt.id)).status == "draft"


async def test_done_rejects_unassigned_items(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    bot, dispatcher = dispatcher_factory()
    await _start(store, bot, dispatcher, receipt.id)
    await _feed(bot, dispatcher, callback_update(wc("done", receipt.id), user_id=1))
    assert (await store.get_receipt(receipt.id)).status == "draft"
    answers = callback_answers(bot.session)
    assert any("need a sharer" in (answer.text or "") for answer in answers)


async def test_duplicate_toggle_is_idempotent(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    item = (await store.get_receipt_items(receipt.id))[0]
    bot, dispatcher = dispatcher_factory()
    await _start(store, bot, dispatcher, receipt.id)
    for _ in range(2):
        await _assign(bot, dispatcher, receipt.id, item.id, user_id=1)
    assert len(await store.list_shares(receipt.id)) == 1


async def test_select_all_clear_and_assign_page(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    bot, dispatcher = dispatcher_factory()
    await _start(store, bot, dispatcher, receipt.id)
    await _feed(bot, dispatcher, callback_update(wc("all", receipt.id), user_id=1))
    assert len(await store.list_shares(receipt.id)) == 3
    await _feed(bot, dispatcher, callback_update(wc("none", receipt.id), user_id=1))
    assert await store.list_shares(receipt.id) == []
    await _feed(bot, dispatcher, callback_update(wc("me", receipt.id), user_id=2))
    shares = await store.list_shares(receipt.id)
    assert len(shares) == 3
    participants = await store.list_participants(receipt.id)
    sam = next(item for item in participants if item.display_name == "Sam")
    assert all(share.participant_id == sam.id for share in shares)


async def test_pagination_second_page(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store, item_totals=tuple([247] * 9 + [252]))
    bot, dispatcher = dispatcher_factory()
    await _start(store, bot, dispatcher, receipt.id)
    first = sent_texts(bot.session)[-1]
    assert "Page 1 of 2" in first
    await _feed(
        bot,
        dispatcher,
        callback_update(wc("page", receipt.id, page=1), user_id=1),
    )
    second = edited_texts(bot.session)[-1]
    assert "Page 2 of 2" in second
    await _feed(
        bot,
        dispatcher,
        callback_update(wc("page", receipt.id, page=99), user_id=1),
    )
    assert "Page 2 of 2" in edited_texts(bot.session)[-1]


async def test_guest_flow_and_host_coverage(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    items = await store.get_receipt_items(receipt.id)
    bot, dispatcher = dispatcher_factory()
    await _start(store, bot, dispatcher, receipt.id)
    await _feed(bot, dispatcher, callback_update(wc("guestadd", receipt.id), user_id=1))
    await dispatcher.feed_update(
        bot, message_update("Jordan", user_id=1, update_id=COUNTER + 2)
    )
    participants = await store.list_participants(receipt.id)
    guest = next(item for item in participants if item.is_guest)
    assert guest.display_name == "Jordan"
    await _feed(bot, dispatcher, callback_update(wc("members", receipt.id), user_id=1))
    assert "Jordan" in edited_texts(bot.session)[-1]
    await _feed(
        bot,
        dispatcher,
        callback_update(
            wc("pm", receipt.id, participant_id=guest.id, page=0), user_id=1
        ),
    )
    assert "Assigning for Jordan" in edited_texts(bot.session)[-1]
    await _feed(
        bot,
        dispatcher,
        callback_update(
            wc(
                "set",
                receipt.id,
                item_id=items[0].id,
                participant_id=guest.id,
                selected=1,
            ),
            user_id=1,
        ),
    )
    await _assign(bot, dispatcher, receipt.id, items[1].id, user_id=1)
    await _assign(bot, dispatcher, receipt.id, items[2].id, user_id=1)
    await _feed(bot, dispatcher, callback_update(wc("done", receipt.id), user_id=1))
    await _feed(bot, dispatcher, callback_update(wc("confirm", receipt.id), user_id=1))
    finalized = await store.get_receipt(receipt.id)
    assert finalized is not None and finalized.status == "finalized"
    expense = await store.get_expense_for_receipt(receipt.id)
    assert expense is not None
    assert sum(share.amount_cents for share in expense.shares) == 3098
    assert expense.shares[0].user_id == 1
    assert expense.shares[0].amount_cents == 3098


async def test_non_host_cannot_assign_guest(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    guest = await store.add_guest_participant(
        receipt.id, display_name="Jordan", added_by_user_id=1
    )
    bot, dispatcher = dispatcher_factory()
    await _start(store, bot, dispatcher, receipt.id, user_id=1)
    await _feed(
        bot,
        dispatcher,
        callback_update(
            wc("pm", receipt.id, participant_id=guest.id), user_id=2
        ),
    )
    answers = callback_answers(bot.session)
    assert any("host" in (answer.text or "").lower() for answer in answers)


async def test_equal_split_mode(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    bot, dispatcher = dispatcher_factory()
    await _start(store, bot, dispatcher, receipt.id)
    await _feed(
        bot,
        dispatcher,
        callback_update(wc("mode", receipt.id, value="equal"), user_id=1),
    )
    updated = await store.get_receipt(receipt.id)
    assert updated is not None and updated.split_mode == "equal"
    await _feed(bot, dispatcher, callback_update(wc("done", receipt.id), user_id=1))
    allocations = await store.list_allocations(receipt.id)
    assert len(allocations) == 3
    assert sum(item.total_cents for item in allocations) == 3098
    await _feed(bot, dispatcher, callback_update(wc("confirm", receipt.id), user_id=1))
    assert (await store.get_receipt(receipt.id)).status == "finalized"


async def test_edit_reopens_ready_split(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    items = await store.get_receipt_items(receipt.id)
    bot, dispatcher = dispatcher_factory()
    await _start(store, bot, dispatcher, receipt.id)
    for item in items:
        await _assign(bot, dispatcher, receipt.id, item.id, user_id=1)
    await _feed(bot, dispatcher, callback_update(wc("done", receipt.id), user_id=1))
    assert (await store.get_receipt(receipt.id)).status == "ready"
    await _feed(bot, dispatcher, callback_update(wc("edit", receipt.id), user_id=1))
    reopened = await store.get_receipt(receipt.id)
    assert reopened is not None and reopened.status == "draft"
    assert await store.list_allocations(receipt.id) == []


async def test_cross_chat_callback_is_rejected(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    bot, dispatcher = dispatcher_factory()
    await _feed(
        bot,
        dispatcher,
        callback_update(wc("page", receipt.id), chat_id=-2002, user_id=1),
    )
    answers = callback_answers(bot.session)
    assert any("not found" in (answer.text or "").lower() for answer in answers)
    assert await store.list_shares(receipt.id) == []


async def test_malformed_and_unknown_callbacks(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    bot, dispatcher = dispatcher_factory()
    await _feed(bot, dispatcher, callback_update("wz:set:oops", user_id=1))
    assert callback_answers(bot.session)[-1].text
    await _feed(
        bot,
        dispatcher,
        callback_update("wz:unknown_action:" + str(receipt.id), user_id=1),
    )
    assert "no longer available" in (callback_answers(bot.session)[-1].text or "").lower()


async def test_cancelled_receipt_callback_is_stale(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    await store.cancel_receipt(receipt.id, -1001)
    bot, dispatcher = dispatcher_factory()
    await _feed(bot, dispatcher, callback_update(wc("page", receipt.id), user_id=1))
    answers = callback_answers(bot.session)
    assert any("cancelled" in (answer.text or "").lower() for answer in answers)


async def test_summary_card_lists_claimed_items(store: Store, dispatcher_factory) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    items = await store.get_receipt_items(receipt.id)
    storage = MemoryStorage()
    bot, dispatcher = dispatcher_factory(storage=storage)
    await _start(store, bot, dispatcher, receipt.id)
    await _assign(bot, dispatcher, receipt.id, items[0].id, user_id=1)
    await _assign(bot, dispatcher, receipt.id, items[1].id, user_id=2)
    await _assign(bot, dispatcher, receipt.id, items[2].id, user_id=3)
    await _feed(bot, dispatcher, callback_update(wc("done", receipt.id), user_id=1))
    summary = edited_texts(bot.session)[-1]
    assert "Items:" in summary
    assert "Latte" in summary
    assert "Croissant" in summary
    assert "Avocado Toast" in summary
    allocations = await store.list_allocations(receipt.id)
    assert sum(allocation.total_cents for allocation in allocations) == receipt.total_cents
