"""Authorization, activity registration, and actor context middleware."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Chat, Message, TelegramObject, User

from bot.services import Actor
from db.store import Store

LOGGER = logging.getLogger(__name__)


def _extract_chat(event: TelegramObject) -> Chat | None:
    if isinstance(event, Message):
        return event.chat
    if isinstance(event, CallbackQuery) and event.message is not None:
        return event.message.chat
    return None


class AuthMiddleware(BaseMiddleware):
    """Enforce the optional allowlist and register the current chat member."""

    def __init__(self, allowed_user_ids: frozenset[int] | None = None) -> None:
        self.allowed_user_ids = allowed_user_ids or frozenset()

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user: User | None = data.get("event_from_user")
        if user is None:
            user = getattr(event, "from_user", None)
        if user is None or user.is_bot:
            return None
        if self.allowed_user_ids and user.id not in self.allowed_user_ids:
            LOGGER.warning("unauthorized_update", extra={"user_id": user.id})
            if isinstance(event, CallbackQuery):
                await event.answer("You are not authorized to use this bot.", show_alert=True)
            elif isinstance(event, Message) and event.chat.type == "private":
                await event.answer("You are not authorized to use this bot.")
            return None

        chat = _extract_chat(event)
        if chat is None:
            return None
        store: Store | None = data.get("store")
        if store is None:
            return None
        display_name = user.full_name or user.first_name or "Telegram user"
        chat_title = chat.title or display_name
        await store.register_activity(
            chat_id=chat.id,
            chat_type=chat.type,
            chat_title=chat_title,
            user_id=user.id,
            username=user.username,
            display_name=display_name,
        )
        data["actor"] = Actor(
            user_id=user.id,
            display_name=display_name,
            username=user.username,
            chat_id=chat.id,
            chat_type=chat.type,
            chat_title=chat_title,
        )
        return await handler(event, data)
