"""Shared fixtures and fake Telegram transport for offline tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import TelegramMethod
from aiogram.types import (
    Chat,
    File,
    Message,
    Update,
    User,
)

from bot.factory import create_dispatcher
from bot.services import ScanResult
from config import Settings
from db.models import ItemInput
from db.store import Store
from ocr.models import ParsedItem, ReceiptDraft

BOT_TOKEN = "123456:TEST-TOKEN"


class FakeSession(BaseSession):
    """In-memory Bot API session that records every outbound method."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[TelegramMethod[Any]] = []
        self.responses: dict[str, Any] = {}
        self.next_message_id = 500
        self.closed = False
        self.file_bytes = b"fake-photo-bytes"

    async def close(self) -> None:
        self.closed = True

    def _message(
        self, bot: Bot, chat_id: int, text: str | None, message_id: int | None = None
    ) -> Message:
        self.next_message_id += 1
        return Message(
            message_id=message_id or self.next_message_id,
            date=datetime.now(UTC),
            chat=Chat(id=chat_id, type="private"),
            from_user=User(id=1, is_bot=True, first_name="Expense Splitter"),
            text=text,
        ).as_(bot)

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[Any],
        timeout: int | None = None,
    ) -> Any:
        self.requests.append(method)
        name = type(method).__name__
        if name in self.responses:
            response = self.responses[name]
            return response(method) if callable(response) else response
        if name == "SendMessage":
            return self._message(bot, int(method.chat_id), method.text)
        if name == "EditMessageText":
            return self._message(bot, int(method.chat_id), method.text, int(method.message_id))
        if name == "SendDocument":
            return self._message(bot, int(method.chat_id), None)
        if name == "AnswerCallbackQuery":
            return True
        if name == "SendChatAction":
            return True
        if name == "SetMyCommands":
            return True
        if name == "DeleteMessage":
            return True
        if name == "GetFile":
            return File(
                file_id=method.file_id,
                file_unique_id="unique",
                file_size=len(self.file_bytes),
                file_path="receipts/photo.jpg",
            )
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="Expense Splitter", username="split_bot")
        raise AssertionError(f"Unhandled Telegram method in tests: {name}")

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ):
        yield self.file_bytes


def make_bot(session: FakeSession | None = None) -> Bot:
    return Bot(
        token=BOT_TOKEN,
        session=session or FakeSession(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def _user(user_id: int, name: str, username: str | None = None) -> dict[str, Any]:
    return {
        "id": user_id,
        "is_bot": False,
        "first_name": name,
        "username": username,
    }


def _chat(chat_id: int, chat_type: str = "supergroup", title: str = "Test Group") -> dict[str, Any]:
    payload: dict[str, Any] = {"id": chat_id, "type": chat_type}
    if chat_type != "private":
        payload["title"] = title
    return payload


def message_update(
    text: str | None = None,
    *,
    chat_id: int = -1001,
    chat_type: str = "supergroup",
    title: str = "Test Group",
    user_id: int = 1,
    name: str = "Aria",
    username: str | None = "aria",
    update_id: int = 1,
    message_id: int = 10,
    photo: bool = False,
) -> Update:
    payload: dict[str, Any] = {
        "update_id": update_id,
        "message": {
            "message_id": message_id,
            "date": int(datetime.now(UTC).timestamp()),
            "chat": _chat(chat_id, chat_type, title),
            "from": _user(user_id, name, username),
        },
    }
    if text is not None:
        payload["message"]["text"] = text
    if photo:
        payload["message"]["photo"] = [
            {
                "file_id": "small-file",
                "file_unique_id": "small-unique",
                "width": 90,
                "height": 90,
                "file_size": 120,
            },
            {
                "file_id": "large-file",
                "file_unique_id": "large-unique",
                "width": 800,
                "height": 1200,
                "file_size": 2048,
            },
        ]
    return Update.model_validate(payload)


def callback_update(
    data: str,
    *,
    chat_id: int = -1001,
    chat_type: str = "supergroup",
    title: str = "Test Group",
    user_id: int = 1,
    name: str = "Aria",
    username: str | None = "aria",
    update_id: int = 2,
    message_id: int = 50,
    text: str = "card",
) -> Update:
    payload = {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb-{update_id}",
            "from": _user(user_id, name, username),
            "chat_instance": "chat-instance",
            "data": data,
            "message": {
                "message_id": message_id,
                "date": int(datetime.now(UTC).timestamp()),
                "chat": _chat(chat_id, chat_type, title),
                "text": text,
            },
        },
    }
    return Update.model_validate(payload)


def sent_requests(session: FakeSession, name: str) -> list[Any]:
    return [request for request in session.requests if type(request).__name__ == name]


def sent_texts(session: FakeSession) -> list[str]:
    return [request.text for request in sent_requests(session, "SendMessage") if request.text]


def edited_texts(session: FakeSession) -> list[str]:
    return [request.text for request in sent_requests(session, "EditMessageText") if request.text]


def callback_answers(session: FakeSession) -> list[Any]:
    return sent_requests(session, "AnswerCallbackQuery")


class FakeScanner:
    def __init__(self, result: ScanResult) -> None:
        self.result = result
        self.calls: list[bytes] = []

    async def scan(self, data: bytes) -> ScanResult:
        self.calls.append(data)
        return self.result


class FakeFetcher:
    def __init__(self, data: bytes = b"image-bytes", error: Exception | None = None) -> None:
        self.data = data
        self.error = error
        self.calls: list[str] = []

    async def fetch(self, bot: Bot, file_id: str) -> bytes:
        self.calls.append(file_id)
        if self.error is not None:
            raise self.error
        return self.data


def stub_draft(*, source: str = "ocr", total_cents: int = 3098) -> ReceiptDraft:
    return ReceiptDraft(
        merchant="Blue Bottle Coffee",
        receipt_date=date(2024, 2, 14),
        currency="USD",
        items=(
            ParsedItem(name="Latte", quantity=2, unit_price_cents=450, total_cents=900),
            ParsedItem(name="Croissant", quantity=1, unit_price_cents=425, total_cents=425),
            ParsedItem(name="Avocado Toast", quantity=1, unit_price_cents=1150, total_cents=1150),
        ),
        subtotal_cents=2475,
        tax_cents=223,
        tip_cents=400,
        total_cents=total_cents,
        source=source,
    )


async def seed_group(
    store: Store,
    users: tuple[tuple[int, str], ...] = ((1, "Aria"), (2, "Sam"), (3, "Riley")),
    *,
    chat_id: int = -1001,
    chat_type: str = "supergroup",
    title: str = "Test Group",
) -> None:
    for user_id, name in users:
        await store.register_activity(
            chat_id=chat_id,
            chat_type=chat_type,
            chat_title=title,
            user_id=user_id,
            username=name.lower(),
            display_name=name,
        )


async def seed_receipt(
    store: Store,
    *,
    chat_id: int = -1001,
    created_by: int = 1,
    merchant: str = "Blue Bottle Coffee",
    subtotal_cents: int = 2475,
    tax_cents: int = 223,
    tip_cents: int = 400,
    total_cents: int = 3098,
    item_totals: tuple[int, ...] = (900, 425, 1150),
) -> Any:
    names = ("Latte", "Croissant", "Avocado Toast", "Salad", "Soup", "Juice", "Pasta", "Cake")
    items = [
        ItemInput(
            name=names[index % len(names)],
            quantity_milli=1000,
            unit_price_cents=amount,
            total_cents=amount,
        )
        for index, amount in enumerate(item_totals)
    ]
    return await store.create_receipt(
        chat_id=chat_id,
        created_by=created_by,
        merchant=merchant,
        receipt_date=date(2024, 2, 14),
        currency="USD",
        items=items,
        subtotal_cents=subtotal_cents,
        tax_cents=tax_cents,
        tip_cents=tip_cents,
        total_cents=total_cents,
        category="dining",
        source="ocr",
        split_mode="items",
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        bot_token=BOT_TOKEN,
        database_path=tmp_path / "data" / "test.db",
        export_dir=tmp_path / "data" / "exports",
        heartbeat_path=tmp_path / "data" / "heartbeat.json",
        scheduler_enabled=False,
        allowed_user_ids="",
    )


@pytest.fixture
async def store(tmp_path: Path) -> Store:
    database = Store(tmp_path / "test.db")
    await database.connect()
    await database.initialize()
    yield database
    await database.close()


@pytest.fixture
def dispatcher_factory(store: Store, settings: Settings):
    def _factory(
        *,
        scanner: FakeScanner | None = None,
        fetcher: FakeFetcher | None = None,
        storage: MemoryStorage | None = None,
    ) -> tuple[Bot, Dispatcher]:
        bot = make_bot()
        dispatcher = create_dispatcher(
            settings,
            store,
            scanner=scanner or FakeScanner(ScanResult(draft=stub_draft())),
            photo_fetcher=fetcher or FakeFetcher(),
            storage=storage or MemoryStorage(),
        )
        return bot, dispatcher

    return _factory


@pytest.fixture
def session() -> FakeSession:
    return FakeSession()


def read_fixture(name: str) -> str:
    return (Path(__file__).resolve().parent.parent / "fixtures" / name).read_text(encoding="utf-8")
