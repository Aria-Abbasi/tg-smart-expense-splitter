"""Application configuration loaded from environment variables.

The settings object is deliberately lazy: importing the application never requires a
live bot token, which keeps tests, migrations, and the health checker independent of
Telegram connectivity.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SUPPORTED_CURRENCIES = frozenset({"USD", "EUR", "GBP", "CAD", "AUD", "INR", "JPY"})
SUPPORTED_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


class ConfigurationError(RuntimeError):
    """Raised when configuration cannot support the requested operation."""


class Settings(BaseSettings):
    """Runtime configuration.

    Values are read from process environment variables and from a local .env file.
    Unknown variables are ignored so that deployment platforms can inject extra
    metadata without breaking startup.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    bot_token: SecretStr = SecretStr("")
    allowed_user_ids: str = ""
    database_path: Path = Path("data/expenses.db")
    export_dir: Path = Path("data/exports")
    log_level: str = "INFO"
    default_currency: str = "USD"
    ocr_languages: str = "eng"
    ocr_psm: int = Field(default=6, ge=3, le=13)
    ocr_max_image_dimension: int = Field(default=1800, ge=600, le=4000)
    receipt_max_bytes: int = Field(default=8_000_000, ge=100_000, le=20_000_000)
    telegram_request_timeout: int = Field(default=30, ge=5, le=120)
    scheduler_enabled: bool = True
    budget_alert_hour_utc: int = Field(default=9, ge=0, le=23)
    heartbeat_path: Path = Path("data/heartbeat.json")
    heartbeat_interval_seconds: int = Field(default=30, ge=5, le=600)

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in SUPPORTED_LOG_LEVELS:
            allowed = ", ".join(sorted(SUPPORTED_LOG_LEVELS))
            raise ValueError(f"LOG_LEVEL must be one of: {allowed}")
        return normalized

    @field_validator("default_currency")
    @classmethod
    def _validate_currency(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in SUPPORTED_CURRENCIES:
            allowed = ", ".join(sorted(SUPPORTED_CURRENCIES))
            raise ValueError(f"DEFAULT_CURRENCY must be one of: {allowed}")
        return normalized

    @field_validator("ocr_languages")
    @classmethod
    def _validate_languages(cls, value: str) -> str:
        cleaned = ",".join(part.strip() for part in value.split(",") if part.strip())
        if not cleaned:
            raise ValueError("OCR_LANGUAGES must contain at least one language code")
        if not re.fullmatch(r"[A-Za-z0-9_,+\-]+", cleaned):
            raise ValueError("OCR_LANGUAGES contains unsupported characters")
        return cleaned

    @field_validator("heartbeat_interval_seconds")
    @classmethod
    def _validate_heartbeat_interval(cls, value: int) -> int:
        if value < 5:
            raise ValueError("HEARTBEAT_INTERVAL_SECONDS must be at least 5")
        return value

    @property
    def allowed_ids(self) -> frozenset[int]:
        """Parse the allowlist into integer Telegram user IDs."""

        raw = self.allowed_user_ids.replace(";", ",").replace(" ", ",")
        identifiers: set[int] = set()
        for chunk in raw.split(","):
            token = chunk.strip()
            if not token:
                continue
            try:
                identifier = int(token)
            except ValueError as exc:
                raise ValueError(f"ALLOWED_USER_IDS contains a non-numeric value: {token!r}") from exc
            if identifier <= 0:
                raise ValueError("ALLOWED_USER_IDS values must be positive integers")
            identifiers.add(identifier)
        return frozenset(identifiers)

    @property
    def timezone(self) -> ZoneInfo:
        """Return a UTC zone used for rendering and scheduling boundaries."""

        try:
            return ZoneInfo("UTC")
        except ZoneInfoNotFoundError as exc:  # pragma: no cover - platform data is normally present
            raise ConfigurationError("The system timezone database is unavailable") from exc

    def require_bot_token(self) -> str:
        token = self.bot_token.get_secret_value().strip()
        if not token:
            raise ConfigurationError("BOT_TOKEN is required to start the polling process")
        if ":" not in token:
            raise ConfigurationError("BOT_TOKEN is malformed: expected '<numeric id>:<secret>'")
        return token

    def ensure_directories(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.export_dir.mkdir(parents=True, exist_ok=True)
        self.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings instance."""

    return Settings()


def reset_settings_cache() -> None:
    """Clear the cached settings object (used by tests and reload tooling)."""

    get_settings.cache_clear()
