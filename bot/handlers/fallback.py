"""Last-resort handlers for stale callbacks and unrecognized messages."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message

LOGGER = logging.getLogger(__name__)

router = Router(name="fallback")


@router.callback_query()
async def stale_callback(callback: CallbackQuery) -> None:
    LOGGER.info("stale_callback", extra={"data": (callback.data or "")[:64]})
    await callback.answer(
        "This action is no longer available. Use /history or /newreceipt to continue.",
        show_alert=True,
    )


@router.message(F.text)
async def unknown_text(message: Message) -> None:
    if message.chat.type != "private":
        return
    await message.answer(
        "I did not recognize that message. Use /help to see the commands, "
        "or /newreceipt to scan a receipt."
    )


@router.message(F.photo)
async def unexpected_photo(message: Message) -> None:
    if message.chat.type != "private":
        return
    await message.answer("Use /newreceipt before sending a receipt photo.")


@router.message()
async def unexpected_message(message: Message) -> None:
    if message.chat.type != "private":
        return
    await message.answer("Send /help to see what I can do.")
