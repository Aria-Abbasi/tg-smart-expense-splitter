"""Process heartbeat and container health checks."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from config import Settings


@dataclass(frozen=True, slots=True)
class HealthReport:
    healthy: bool
    checks: dict[str, bool] = field(default_factory=dict)
    detail: str = ""

    def to_dict(self) -> dict[str, object]:
        return {"healthy": self.healthy, "checks": self.checks, "detail": self.detail}


def write_heartbeat(path: str | Path, now: datetime | None = None) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    timestamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
    payload = {"pid": os.getpid(), "written_at": timestamp}
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    temporary.replace(target)


def check_heartbeat(
    path: str | Path, *, max_age_seconds: int = 180, now: datetime | None = None
) -> bool:
    target = Path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
        written_at = datetime.fromisoformat(payload["written_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if written_at.tzinfo is None:
        written_at = written_at.replace(tzinfo=UTC)
    reference = (now or datetime.now(UTC)).astimezone(UTC)
    age = (reference - written_at.astimezone(UTC)).total_seconds()
    return 0 <= age <= max_age_seconds


def check_database(path: str | Path) -> bool:
    target = Path(path)
    if not target.exists():
        return False
    try:
        connection = sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return False
    try:
        row = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False
    finally:
        connection.close()


def build_report(
    settings: Settings,
    *,
    max_heartbeat_age: int = 180,
    now: datetime | None = None,
) -> HealthReport:
    checks = {
        "database": check_database(settings.database_path),
        "heartbeat": check_heartbeat(
            settings.heartbeat_path,
            max_age_seconds=max_heartbeat_age,
            now=now,
        ),
    }
    healthy = all(checks.values())
    detail = "ok" if healthy else "unhealthy: " + ", ".join(key for key, value in checks.items() if not value)
    return HealthReport(healthy=healthy, checks=checks, detail=detail)


async def heartbeat_loop(path: str | Path, interval_seconds: int, stop: asyncio.Event) -> None:
    """Refresh the liveness file until the stop event is set."""

    while not stop.is_set():
        try:
            write_heartbeat(path)
        except OSError:
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=max(5, interval_seconds))
        except TimeoutError:
            continue


def main() -> int:
    from config import get_settings

    settings = get_settings()
    report = build_report(settings)
    print(json.dumps(report.to_dict(), sort_keys=True))
    return 0 if report.healthy else 1


if __name__ == "__main__":
    sys.exit(main())
