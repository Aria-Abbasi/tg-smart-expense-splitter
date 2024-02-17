"""XLSX and CSV export commands and report-card download buttons."""

from __future__ import annotations

import asyncio
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, Message

from bot.handlers.common import CommandError, command_payload, parse_month_argument
from bot.keyboards import ReceiptCB
from bot.services import Actor
from config import Settings
from db.store import Store
from finance.money import MoneyError, parse_month
from finance.reports import build_csv_zip, build_xlsx, export_filename

LOGGER = logging.getLogger(__name__)

router = Router(name="exports")
ALLOWED_KINDS = {"xlsx", "csv"}


async def _deliver_export(
    message: Message,
    *,
    store: Store,
    actor: Actor,
    settings: Settings,
    kind: str,
    month: str,
) -> None:
    filename = export_filename(month, kind)
    job = await store.create_export_job(
        chat_id=actor.chat_id,
        user_id=actor.user_id,
        kind=kind,
        month=month,
        file_name=filename,
    )
    try:
        dataset = await store.export_dataset(actor.chat_id, month, settings.default_currency)
        if kind == "xlsx":
            payload = await asyncio.to_thread(build_xlsx, dataset)
        else:
            payload = await asyncio.to_thread(build_csv_zip, dataset)
        row_count = (
            len(dataset.receipts)
            + len(dataset.items)
            + len(dataset.allocations)
            + len(dataset.settlements)
            + len(dataset.category_totals)
        )
        try:
            await message.bot.send_chat_action(actor.chat_id, "upload_document")
        except TelegramBadRequest:
            LOGGER.info("chat_action_failed")
        export_path = settings.export_dir / filename
        export_path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(export_path.write_bytes, payload)
        try:
            document = FSInputFile(export_path, filename=filename)
            await message.answer_document(
                document,
                caption=(
                    f"{kind.upper()} export for {month} · {settings.default_currency} · "
                    f"{len(dataset.receipts)} receipt(s)"
                ),
            )
        finally:
            export_path.unlink(missing_ok=True)
        await store.complete_export_job(job.id, row_count)
        LOGGER.info("export_completed", extra={"job_id": job.id, "kind": kind})
    except Exception:
        await store.fail_export_job(job.id, "export generation failed")
        raise


@router.message(Command("export"))
async def cmd_export(
    message: Message,
    store: Store,
    actor: Actor,
    settings: Settings,
) -> None:
    payload = command_payload(message)
    parts = payload.split()
    if not parts or parts[0].lower() not in ALLOWED_KINDS:
        await message.answer("Usage: /export xlsx|csv [YYYY-MM]")
        return
    kind = parts[0].lower()
    try:
        month = parse_month_argument(" ".join(parts[1:]))
    except (CommandError, MoneyError):
        await message.answer("Usage: /export xlsx|csv [YYYY-MM]")
        return
    await _deliver_export(
        message,
        store=store,
        actor=actor,
        settings=settings,
        kind=kind,
        month=month,
    )


@router.callback_query(ReceiptCB.filter(F.action == "export"))
async def cb_export(
    callback: CallbackQuery,
    store: Store,
    actor: Actor,
    settings: Settings,
    callback_data: ReceiptCB,
) -> None:
    value = callback_data.value
    if "|" not in value:
        await callback.answer("This export button is no longer valid.", show_alert=True)
        return
    kind, month = value.split("|", 1)
    kind = kind.lower()
    if kind not in ALLOWED_KINDS or not month:
        await callback.answer("This export button is no longer valid.", show_alert=True)
        return
    try:
        month = parse_month(month)
    except MoneyError:
        await callback.answer("This export button is no longer valid.", show_alert=True)
        return
    await callback.answer("Preparing your export.")
    if isinstance(callback.message, Message):
        await _deliver_export(
            callback.message,
            store=store,
            actor=actor,
            settings=settings,
            kind=kind,
            month=month,
        )
        return
    try:
        await callback.bot.send_message(
            callback.from_user.id,
            "Open a chat with the bot and run /export to download the report.",
        )
    except TelegramBadRequest:
        LOGGER.info("export_fallback_failed")
