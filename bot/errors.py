"""Global error handler that logs failures and returns a safe message."""

from __future__ import annotations

import logging
import uuid

from aiogram import Bot
from aiogram.types import ErrorEvent

LOGGER = logging.getLogger(__name__)

FRIENDLY_MESSAGE = "Something went wrong. Please try again in a moment."


async def handle_error(event: ErrorEvent, bot: Bot) -> None:
    reference = uuid.uuid4().hex[:8]
    update = event.update
    LOGGER.exception(
        "unhandled_update",
        extra={
            "reference": reference,
            "update_id": getattr(update, "update_id", None),
        },
    )
    try:
        if update.callback_query is not None:
            await update.callback_query.answer(
                f"{FRIENDLY_MESSAGE} Reference: {reference}",
                show_alert=True,
            )
        elif update.message is not None:
            await update.message.answer(f"{FRIENDLY_MESSAGE} Reference: {reference}")
        elif update.edited_message is not None:
            await update.edited_message.answer(f"{FRIENDLY_MESSAGE} Reference: {reference}")
    except Exception:
        LOGGER.exception("error_reply_failed", extra={"reference": reference})
