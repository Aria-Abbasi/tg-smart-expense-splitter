"""Bot-facing adapters: actor context, photo download, OCR scan, safe replies."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message

from config import Settings
from ocr.models import ReceiptDraft, ReceiptParseError
from ocr.preprocess import UnreadableImage, preprocess_receipt_image, save_temp_png
from ocr.receipt_parser import extract_receipt_text, parse_receipt_text

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Actor:
    user_id: int
    display_name: str
    username: str | None
    chat_id: int
    chat_type: str
    chat_title: str

    @property
    def is_private(self) -> bool:
        return self.chat_type == "private"


class PhotoFetchError(RuntimeError):
    """Raised when a Telegram photo cannot be downloaded."""


class PhotoTooLarge(PhotoFetchError):
    """Raised when a photo exceeds the configured size limit."""


class TelegramPhotoFetcher:
    """Download receipt photos through the Telegram Bot API."""

    def __init__(self, max_bytes: int, timeout: int = 30) -> None:
        self.max_bytes = max_bytes
        self.timeout = timeout

    async def fetch(self, bot: Bot, file_id: str) -> bytes:
        try:
            telegram_file = await bot.get_file(file_id)
        except Exception as exc:
            raise PhotoFetchError("Telegram file metadata is unavailable") from exc
        if telegram_file.file_size and telegram_file.file_size > self.max_bytes:
            raise PhotoTooLarge("Receipt photo is too large")
        if not telegram_file.file_path:
            raise PhotoFetchError("Telegram did not provide a file path")
        try:
            stream = await bot.download_file(telegram_file.file_path, timeout=self.timeout)
        except Exception as exc:
            raise PhotoFetchError("Telegram file download failed") from exc
        if stream is None:
            raise PhotoFetchError("Telegram returned an empty file stream")
        data = stream.read()
        if len(data) > self.max_bytes:
            raise PhotoTooLarge("Receipt photo is too large")
        if not data:
            raise PhotoFetchError("Receipt photo is empty")
        return data


@dataclass(frozen=True, slots=True)
class ScanResult:
    draft: ReceiptDraft | None = None
    error: str | None = None


class ReceiptScanner:
    """Preprocess an image on a worker thread, OCR it, and parse the text."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def scan(self, data: bytes) -> ScanResult:
        try:
            processed = await asyncio.to_thread(
                preprocess_receipt_image,
                data,
                self.settings.ocr_max_image_dimension,
            )
        except UnreadableImage:
            LOGGER.info("receipt_image_unreadable")
            return ScanResult(error="unreadable_image")
        except ValueError:
            LOGGER.info("receipt_image_invalid")
            return ScanResult(error="unreadable_image")

        path: Path | None = None
        try:
            path = await asyncio.to_thread(save_temp_png, processed.binary)
            text = await asyncio.to_thread(
                extract_receipt_text,
                path,
                languages=self.settings.ocr_languages,
                psm=self.settings.ocr_psm,
            )
        finally:
            if path is not None:
                path.unlink(missing_ok=True)
        if not text:
            LOGGER.info("receipt_ocr_empty")
            return ScanResult(error="ocr_empty")
        try:
            draft = await asyncio.to_thread(
                parse_receipt_text,
                text,
                default_currency=self.settings.default_currency,
                source="ocr",
            )
        except ReceiptParseError:
            LOGGER.info("receipt_parse_failed")
            return ScanResult(error="parse_failed")
        LOGGER.info("receipt_scan_ok", extra={"item_count": len(draft.items)})
        return ScanResult(draft=draft)


async def edit_or_send(
    callback: CallbackQuery,
    text: str,
    *,
    reply_markup=None,
) -> None:
    """Edit the callback message, falling back to a fresh message when needed."""

    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text, reply_markup=reply_markup)
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            LOGGER.info("callback_edit_failed", extra={"reason": str(exc)[:120]})
    try:
        await callback.bot.send_message(
            callback.from_user.id,
            text,
            reply_markup=reply_markup,
        )
    except TelegramBadRequest:
        LOGGER.warning("callback_fallback_send_failed")

