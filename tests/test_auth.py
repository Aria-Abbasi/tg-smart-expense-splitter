"""Authorization middleware and activity registration tests."""

from __future__ import annotations

from pathlib import Path

from aiogram import Bot, Dispatcher

from bot.factory import create_dispatcher
from bot.services import ScanResult
from config import Settings
from db.store import Store
from tests.conftest import (
    FakeFetcher,
    FakeScanner,
    callback_answers,
    callback_update,
    make_bot,
    message_update,
    sent_texts,
    stub_draft,
)


def _restricted_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        bot_token="123456:TEST",
        database_path=tmp_path / "restricted.db",
        export_dir=tmp_path / "exports",
        heartbeat_path=tmp_path / "heartbeat.json",
        allowed_user_ids="999",
    )


def _dispatcher(settings: Settings, store: Store) -> tuple[Bot, Dispatcher]:
    bot = make_bot()
    dispatcher = create_dispatcher(
        settings,
        store,
        scanner=FakeScanner(ScanResult(draft=stub_draft())),
        photo_fetcher=FakeFetcher(),
    )
    return bot, dispatcher


async def test_allowlisted_user_passes_and_is_registered(store: Store, tmp_path: Path) -> None:
    settings = _restricted_settings(tmp_path)
    bot, dispatcher = _dispatcher(settings, store)
    await dispatcher.feed_update(
        bot,
        message_update(
            "/start",
            chat_id=999,
            chat_type="private",
            user_id=999,
            name="Allowed",
            username="allowed",
        ),
    )
    assert any("Smart Expense Splitter" in text for text in sent_texts(bot.session))
    member = await store.get_member(999, 999)
    assert member is not None and member.display_name == "Allowed"


async def test_unauthorized_private_message_is_blocked(store: Store, tmp_path: Path) -> None:
    settings = _restricted_settings(tmp_path)
    bot, dispatcher = _dispatcher(settings, store)
    await dispatcher.feed_update(
        bot,
        message_update("/start", chat_id=5, chat_type="private", user_id=5),
    )
    texts = sent_texts(bot.session)
    assert len(texts) == 1
    assert "not authorized" in texts[0]
    assert await store.get_member(5, 5) is None


async def test_unauthorized_group_message_is_silent(store: Store, tmp_path: Path) -> None:
    settings = _restricted_settings(tmp_path)
    bot, dispatcher = _dispatcher(settings, store)
    await dispatcher.feed_update(bot, message_update("/start", user_id=5))
    assert sent_texts(bot.session) == []


async def test_unauthorized_callback_is_answered_with_alert(store: Store, tmp_path: Path) -> None:
    settings = _restricted_settings(tmp_path)
    bot, dispatcher = _dispatcher(settings, store)
    await dispatcher.feed_update(bot, callback_update("rc:new:0", user_id=5))
    answers = callback_answers(bot.session)
    assert len(answers) == 1
    assert answers[0].show_alert is True
    assert "not authorized" in answers[0].text
