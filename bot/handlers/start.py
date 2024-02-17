"""Start, help, and cancel commands."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot.keyboards import main_menu_keyboard
from bot.rendering import cancelled_card, help_text, start_text
from bot.services import Actor
from db.store import Store, StoreError

router = Router(name="start")


@router.message(Command("start"))
async def cmd_start(message: Message, actor: Actor) -> None:
    await message.answer(start_text(actor.chat_title), reply_markup=main_menu_keyboard())


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(help_text())


@router.message(Command("cancel"))
async def cmd_cancel(
    message: Message,
    state: FSMContext,
    store: Store,
    actor: Actor,
) -> None:
    data = await state.get_data()
    current_state = await state.get_state()
    await state.clear()
    receipt_id = data.get("receipt_id")
    if receipt_id:
        receipt = await store.get_receipt_for_chat(int(receipt_id), actor.chat_id)
        if (
            receipt is not None
            and receipt.created_by == actor.user_id
            and receipt.status in {"draft", "ready"}
        ):
            try:
                cancelled = await store.cancel_receipt(receipt.id, actor.chat_id)
            except StoreError:
                await message.answer("The receipt could not be cancelled.")
                return
            await message.answer(cancelled_card(cancelled))
            return
    if current_state is not None:
        await message.answer("Current action cancelled.")
    else:
        await message.answer("Nothing to cancel.")
