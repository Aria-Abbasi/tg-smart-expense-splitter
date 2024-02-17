"""Bot and dispatcher factories with dependency injection."""

from __future__ import annotations

from aiogram import Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import BaseStorage
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from bot import split_wizard
from bot.errors import handle_error
from bot.handlers import budgets, exports, fallback, finance, receipts, start
from bot.middlewares import AuthMiddleware
from bot.services import ReceiptScanner, TelegramPhotoFetcher
from config import Settings
from db.store import Store

BOT_COMMANDS: tuple[BotCommand, ...] = (
    BotCommand(command="start", description="Show the welcome screen and quick actions"),
    BotCommand(command="newreceipt", description="Scan a receipt or paste receipt lines"),
    BotCommand(command="split", description="Open the split wizard for a receipt"),
    BotCommand(command="balance", description="Show net balances for this chat"),
    BotCommand(command="settle", description="Show the shortest settlement plan"),
    BotCommand(command="paid", description="Record a group expense you paid"),
    BotCommand(command="history", description="Browse recent receipts"),
    BotCommand(command="budget", description="Set or list monthly budgets"),
    BotCommand(command="report", description="Show the monthly category report"),
    BotCommand(command="export", description="Download XLSX or CSV"),
    BotCommand(command="whoami", description="Show your Telegram identity"),
    BotCommand(command="cancel", description="Cancel the current action"),
    BotCommand(command="help", description="Show all commands"),
)


def create_bot(settings: Settings) -> Bot:
    session = AiohttpSession(timeout=settings.telegram_request_timeout)
    return Bot(
        token=settings.require_bot_token(),
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def create_dispatcher(
    settings: Settings,
    store: Store,
    *,
    scanner: ReceiptScanner | None = None,
    photo_fetcher: TelegramPhotoFetcher | None = None,
    storage: BaseStorage | None = None,
) -> Dispatcher:
    dispatcher = Dispatcher(
        storage=storage or MemoryStorage(),
        settings=settings,
        store=store,
        scanner=scanner or ReceiptScanner(settings),
        photo_fetcher=photo_fetcher
        or TelegramPhotoFetcher(settings.receipt_max_bytes, settings.telegram_request_timeout),
    )
    auth = AuthMiddleware(settings.allowed_ids)
    dispatcher.message.outer_middleware(auth)
    dispatcher.callback_query.outer_middleware(auth)
    for module in (start, receipts, split_wizard, finance, budgets, exports, fallback):
        dispatcher.include_router(_clone_router(module.router))
    dispatcher.errors.register(handle_error)
    return dispatcher


def _clone_router(template: Router) -> Router:
    """Create a detached copy so several dispatchers can be built from templates."""

    cloned = Router(name=template.name)
    for event_name, observer in template.observers.items():
        cloned.observers[event_name].handlers = list(observer.handlers)
    return cloned


async def set_bot_commands(bot: Bot) -> None:
    await bot.set_my_commands(list(BOT_COMMANDS))
