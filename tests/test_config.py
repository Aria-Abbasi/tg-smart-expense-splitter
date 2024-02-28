"""Configuration validation and parsing tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from config import ConfigurationError, Settings


def test_defaults_are_lazy_and_token_is_optional(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, database_path=tmp_path / "db.sqlite")
    assert settings.bot_token.get_secret_value() == ""
    assert settings.allowed_ids == frozenset()
    assert settings.default_currency == "USD"
    with pytest.raises(ConfigurationError):
        settings.require_bot_token()


def test_token_and_allowlist_parsing(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        bot_token="123:ABC",
        allowed_user_ids="10, 20;30 40",
        database_path=tmp_path / "db.sqlite",
    )
    assert settings.require_bot_token() == "123:ABC"
    assert settings.allowed_ids == frozenset({10, 20, 30, 40})


def test_invalid_allowlist_is_rejected(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, allowed_user_ids="12,abc", database_path=tmp_path / "db.sqlite")
    with pytest.raises(ValueError):
        _ = settings.allowed_ids


def test_invalid_currency_log_level_and_psm() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, default_currency="XYZ")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="LOUD")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ocr_psm=99)


def test_languages_and_directories(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        ocr_languages=" eng, deu ",
        database_path=tmp_path / "nested" / "db.sqlite",
        export_dir=tmp_path / "nested" / "exports",
        heartbeat_path=tmp_path / "nested" / "heartbeat.json",
    )
    assert settings.ocr_languages == "eng,deu"
    assert settings.timezone.key == "UTC"
    settings.ensure_directories()
    assert settings.database_path.parent.is_dir()
    assert settings.export_dir.is_dir()
    assert settings.heartbeat_path.parent.is_dir()
