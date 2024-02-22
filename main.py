"""Process entrypoint for polling, health heartbeat, and scheduler lifecycle."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Any

from aiogram.exceptions import TelegramAPIError

from bot.factory import create_bot, create_dispatcher, set_bot_commands
from bot.health import heartbeat_loop
from bot.logging import setup_logging
from bot.scheduler import build_scheduler
from config import ConfigurationError, Settings, get_settings
from db.store import Store

LOGGER = logging.getLogger(__name__)


async def check_configuration(settings: Settings) -> dict[str, Any]:
    """Validate configuration and database access without contacting Telegram."""

    settings.ensure_directories()
    store = Store(settings.database_path)
    await store.connect()
    try:
        await store.initialize()
        version = await store.schema_version()
    finally:
        await store.close()
    return {
        "bot_token_configured": bool(settings.bot_token.get_secret_value()),
        "allowlist_size": len(settings.allowed_ids),
        "database_path": str(settings.database_path),
        "schema_version": version,
        "default_currency": settings.default_currency,
        "scheduler_enabled": settings.scheduler_enabled,
    }


async def run(settings: Settings) -> None:
    token = settings.require_bot_token()
    setup_logging(settings.log_level, secrets=(token,))
    settings.ensure_directories()
    store = Store(settings.database_path)
    await store.connect()
    await store.initialize()
    bot = create_bot(settings)
    dispatcher = create_dispatcher(settings, store)
    scheduler = build_scheduler(store, bot, settings) if settings.scheduler_enabled else None
    stop = asyncio.Event()
    heartbeat_task = asyncio.create_task(
        heartbeat_loop(settings.heartbeat_path, settings.heartbeat_interval_seconds, stop)
    )
    try:
        try:
            await set_bot_commands(bot)
        except TelegramAPIError:
            LOGGER.warning("command_registration_failed")
        if scheduler is not None:
            scheduler.start()
        LOGGER.info("bot_starting", extra={"allowed_users": len(settings.allowed_ids)})
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
            handle_signals=True,
            close_bot_session=False,
        )
    finally:
        LOGGER.info("bot_stopping")
        stop.set()
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        try:
            await asyncio.wait_for(heartbeat_task, timeout=5)
        except (TimeoutError, asyncio.CancelledError):
            heartbeat_task.cancel()
        await store.close()
        await bot.session.close()


def cli() -> None:
    parser = argparse.ArgumentParser(description="Smart expense splitter Telegram bot")
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate configuration and database access, then exit",
    )
    args = parser.parse_args()
    settings = get_settings()
    if args.check:
        try:
            report = asyncio.run(check_configuration(settings))
        except (ConfigurationError, OSError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            sys.exit(1)
        print(json.dumps({"ok": True, **report}, sort_keys=True))
        return
    try:
        asyncio.run(run(settings))
    except (ConfigurationError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    cli()
