"""SQLite persistence for chats, receipts, ledger entries, budgets, and exports."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from db.models import (
    AllocationInput,
    AllocationRecord,
    BalanceRow,
    BudgetRecord,
    CategoryTotal,
    ChatRecord,
    ExpenseRecord,
    ExpenseShareRecord,
    ExportAllocation,
    ExportDataset,
    ExportItem,
    ExportJobRecord,
    FinalizedReceipt,
    ItemInput,
    ItemRecord,
    MemberRecord,
    MonthlySummary,
    ParticipantRecord,
    ReceiptIssue,
    ReceiptRecord,
    SettlementRecord,
    ShareRecord,
    UserRecord,
    iso_utc,
    parse_date,
    parse_utc,
    utc_now,
)

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 1


class StoreError(RuntimeError):
    """Base class for persistence failures."""


class NotFoundError(StoreError):
    """Raised when a requested row does not exist."""


class ConflictError(StoreError):
    """Raised when a state transition is not allowed."""


class StorePermissionError(StoreError):
    """Raised when a record is used outside its owning chat or user."""


class Store:
    """Async SQLite repository with WAL, foreign keys, and explicit transactions."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._connection: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise StoreError("Database is not connected")
        return self._connection

    async def connect(self) -> None:
        if self._connection is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(self.path)
        connection.row_factory = aiosqlite.Row
        await connection.execute("PRAGMA journal_mode=WAL")
        await connection.execute("PRAGMA foreign_keys=ON")
        await connection.execute("PRAGMA busy_timeout=5000")
        await connection.execute("PRAGMA synchronous=NORMAL")
        self._connection = connection

    async def initialize(self) -> None:
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        async with self._write_lock:
            await self.connection.executescript(schema)
            await self.connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, iso_utc(utc_now())),
            )
            await self.connection.commit()

    async def schema_version(self) -> int:
        cursor = await self.connection.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
        row = await cursor.fetchone()
        return int(row[0])

    async def close(self) -> None:
        if self._connection is not None:
            await self._connection.close()
            self._connection = None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._write_lock:
            connection = self.connection
            try:
                yield connection
            except BaseException:
                await connection.rollback()
                raise
            else:
                await connection.commit()

    # ------------------------------------------------------------------ users
    async def register_activity(
        self,
        *,
        chat_id: int,
        chat_type: str,
        chat_title: str | None,
        user_id: int,
        username: str | None,
        display_name: str,
    ) -> MemberRecord:
        now = iso_utc(utc_now())
        clean_name = display_name.strip()[:64] or "Telegram user"
        async with self.transaction() as connection:
            await connection.execute(
                """
                INSERT INTO users(user_id, username, display_name, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = excluded.username,
                    display_name = excluded.display_name,
                    updated_at = excluded.updated_at
                """,
                (user_id, username, clean_name, now, now),
            )
            await connection.execute(
                """
                INSERT INTO chats(chat_id, title, chat_type, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = excluded.title,
                    chat_type = excluded.chat_type
                """,
                (chat_id, chat_title, chat_type, now),
            )
            await connection.execute(
                """
                INSERT INTO chat_members(chat_id, user_id, display_name, joined_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET display_name = excluded.display_name
                """,
                (chat_id, user_id, clean_name, now),
            )
        member = await self.get_member(chat_id, user_id)
        if member is None:
            raise StoreError("Member registration failed")
        return member

    async def get_user(self, user_id: int) -> UserRecord | None:
        cursor = await self.connection.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        return self._user_from_row(row) if row else None

    async def get_chat(self, chat_id: int) -> ChatRecord | None:
        cursor = await self.connection.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,))
        row = await cursor.fetchone()
        return self._chat_from_row(row) if row else None

    async def get_member(self, chat_id: int, user_id: int) -> MemberRecord | None:
        cursor = await self.connection.execute(
            "SELECT chat_id, user_id, display_name, joined_at "
            "FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cursor.fetchone()
        return self._member_from_row(row) if row else None

    async def list_members(self, chat_id: int) -> list[MemberRecord]:
        cursor = await self.connection.execute(
            "SELECT chat_id, user_id, display_name, joined_at FROM chat_members "
            "WHERE chat_id = ? ORDER BY joined_at, user_id",
            (chat_id,),
        )
        return [self._member_from_row(row) for row in await cursor.fetchall()]

    async def member_count(self, chat_id: int) -> int:
        cursor = await self.connection.execute(
            "SELECT COUNT(*) FROM chat_members WHERE chat_id = ?", (chat_id,)
        )
        row = await cursor.fetchone()
        return int(row[0])

    # --------------------------------------------------------------- receipts
    async def create_receipt(
        self,
        *,
        chat_id: int,
        created_by: int,
        merchant: str,
        receipt_date: date,
        currency: str,
        items: Sequence[ItemInput],
        subtotal_cents: int,
        tax_cents: int,
        tip_cents: int,
        total_cents: int,
        category: str,
        source: str,
        parse_issues: Sequence[ReceiptIssue] = (),
        split_mode: str = "items",
    ) -> ReceiptRecord:
        if not items:
            raise ValueError("A receipt requires at least one item")
        if min(subtotal_cents, tax_cents, tip_cents, total_cents) < 0:
            raise ValueError("Receipt amounts must be non-negative")
        for item in items:
            if item.quantity_milli <= 0 or min(item.unit_price_cents, item.total_cents) < 0:
                raise ValueError("Receipt item values are invalid")
            if not item.name.strip():
                raise ValueError("Receipt item names cannot be empty")
        now = iso_utc(utc_now())
        issues_json = json.dumps([asdict(issue) for issue in parse_issues], ensure_ascii=True)
        async with self.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO receipts(
                    chat_id, created_by, merchant, receipt_date, currency, subtotal_cents,
                    tax_cents, tip_cents, total_cents, status, category, split_mode, source,
                    parse_notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    created_by,
                    merchant.strip()[:120],
                    receipt_date.isoformat(),
                    currency.upper(),
                    subtotal_cents,
                    tax_cents,
                    tip_cents,
                    total_cents,
                    category,
                    split_mode,
                    source,
                    issues_json,
                    now,
                    now,
                ),
            )
            receipt_id = int(cursor.lastrowid)
            for position, item in enumerate(items, start=1):
                await connection.execute(
                    """
                    INSERT INTO receipt_items(
                        receipt_id, position, name, quantity_milli, unit_price_cents, total_cents
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        receipt_id,
                        position,
                        item.name.strip()[:120],
                        item.quantity_milli,
                        item.unit_price_cents,
                        item.total_cents,
                    ),
                )

            cursor = await connection.execute(
                "SELECT user_id, display_name FROM chat_members "
                "WHERE chat_id = ? ORDER BY joined_at, user_id",
                (chat_id,),
            )
            member_rows = await cursor.fetchall()
            participant_ids = set()
            for member in member_rows:
                participant_ids.add(int(member["user_id"]))
                await connection.execute(
                    """
                    INSERT OR IGNORE INTO participants(
                        receipt_id, user_id, added_by_user_id, display_name, is_guest, created_at
                    ) VALUES (?, ?, NULL, ?, 0, ?)
                    """,
                    (receipt_id, int(member["user_id"]), member["display_name"][:64], now),
                )
            if created_by not in participant_ids:
                cursor = await connection.execute(
                    "SELECT display_name FROM users WHERE user_id = ?", (created_by,)
                )
                creator = await cursor.fetchone()
                creator_name = creator["display_name"] if creator else "Organizer"
                await connection.execute(
                    """
                    INSERT OR IGNORE INTO participants(
                        receipt_id, user_id, added_by_user_id, display_name, is_guest, created_at
                    ) VALUES (?, ?, NULL, ?, 0, ?)
                    """,
                    (receipt_id, created_by, creator_name[:64], now),
                )
        receipt = await self.get_receipt(receipt_id)
        if receipt is None:
            raise StoreError("Receipt creation failed")
        return receipt

    async def get_receipt(self, receipt_id: int) -> ReceiptRecord | None:
        cursor = await self.connection.execute("SELECT * FROM receipts WHERE id = ?", (receipt_id,))
        row = await cursor.fetchone()
        return self._receipt_from_row(row) if row else None

    async def get_receipt_for_chat(self, receipt_id: int, chat_id: int) -> ReceiptRecord | None:
        receipt = await self.get_receipt(receipt_id)
        if receipt is None or receipt.chat_id != chat_id:
            return None
        return receipt

    async def list_receipts(self, chat_id: int, *, limit: int = 5, offset: int = 0) -> list[ReceiptRecord]:
        limit = max(1, min(limit, 25))
        offset = max(0, offset)
        cursor = await self.connection.execute(
            "SELECT * FROM receipts WHERE chat_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (chat_id, limit, offset),
        )
        return [self._receipt_from_row(row) for row in await cursor.fetchall()]

    async def count_receipts(self, chat_id: int) -> int:
        cursor = await self.connection.execute(
            "SELECT COUNT(*) FROM receipts WHERE chat_id = ?", (chat_id,)
        )
        row = await cursor.fetchone()
        return int(row[0])

    async def get_receipt_items(self, receipt_id: int) -> list[ItemRecord]:
        cursor = await self.connection.execute(
            "SELECT * FROM receipt_items WHERE receipt_id = ? ORDER BY position, id", (receipt_id,)
        )
        return [self._item_from_row(row) for row in await cursor.fetchall()]

    async def get_item(self, item_id: int) -> ItemRecord | None:
        cursor = await self.connection.execute("SELECT * FROM receipt_items WHERE id = ?", (item_id,))
        row = await cursor.fetchone()
        return self._item_from_row(row) if row else None

    async def update_receipt_totals(
        self,
        receipt_id: int,
        *,
        subtotal_cents: int,
        tax_cents: int,
        tip_cents: int,
        total_cents: int,
        parse_issues: Sequence[ReceiptIssue] = (),
    ) -> ReceiptRecord:
        if min(subtotal_cents, tax_cents, tip_cents, total_cents) < 0:
            raise ValueError("Receipt amounts must be non-negative")
        issues_json = json.dumps([asdict(issue) for issue in parse_issues], ensure_ascii=True)
        async with self.transaction() as connection:
            cursor = await connection.execute(
                """
                UPDATE receipts
                SET subtotal_cents = ?, tax_cents = ?, tip_cents = ?, total_cents = ?,
                    parse_notes = ?, updated_at = ?
                WHERE id = ? AND status = 'draft'
                """,
                (
                    subtotal_cents,
                    tax_cents,
                    tip_cents,
                    total_cents,
                    issues_json,
                    iso_utc(utc_now()),
                    receipt_id,
                ),
            )
            if cursor.rowcount == 0:
                raise ConflictError("Receipt totals can only be edited before confirmation")
        receipt = await self.get_receipt(receipt_id)
        if receipt is None:
            raise NotFoundError("Receipt not found")
        return receipt

    async def set_receipt_category(self, receipt_id: int, category: str) -> ReceiptRecord:
        async with self.transaction() as connection:
            cursor = await connection.execute(
                "UPDATE receipts SET category = ?, updated_at = ? WHERE id = ? AND status = 'draft'",
                (category, iso_utc(utc_now()), receipt_id),
            )
            if cursor.rowcount == 0:
                raise ConflictError("Category can only be changed before confirmation")
        receipt = await self.get_receipt(receipt_id)
        if receipt is None:
            raise NotFoundError("Receipt not found")
        return receipt

    async def set_receipt_split_mode(self, receipt_id: int, mode: str) -> ReceiptRecord:
        if mode not in {"items", "equal"}:
            raise ValueError("Unsupported split mode")
        async with self.transaction() as connection:
            cursor = await connection.execute(
                "UPDATE receipts SET split_mode = ?, updated_at = ? WHERE id = ? AND status = 'draft'",
                (mode, iso_utc(utc_now()), receipt_id),
            )
            if cursor.rowcount == 0:
                raise ConflictError("Split mode can only be changed while editing")
        receipt = await self.get_receipt(receipt_id)
        if receipt is None:
            raise NotFoundError("Receipt not found")
        return receipt

    async def reopen_receipt(self, receipt_id: int, chat_id: int) -> ReceiptRecord:
        async with self.transaction() as connection:
            cursor = await connection.execute(
                "SELECT status, chat_id FROM receipts WHERE id = ?", (receipt_id,)
            )
            row = await cursor.fetchone()
            if row is None or int(row["chat_id"]) != chat_id:
                raise NotFoundError("Receipt not found")
            if row["status"] != "ready":
                raise ConflictError("Only a ready split can be reopened")
            await connection.execute(
                "UPDATE receipts SET status = 'draft', updated_at = ? WHERE id = ?",
                (iso_utc(utc_now()), receipt_id),
            )
            await connection.execute("DELETE FROM split_allocations WHERE receipt_id = ?", (receipt_id,))
        receipt = await self.get_receipt(receipt_id)
        if receipt is None:
            raise NotFoundError("Receipt not found")
        return receipt

    async def cancel_receipt(self, receipt_id: int, chat_id: int) -> ReceiptRecord:
        async with self.transaction() as connection:
            cursor = await connection.execute(
                "SELECT status, chat_id FROM receipts WHERE id = ?", (receipt_id,)
            )
            row = await cursor.fetchone()
            if row is None or int(row["chat_id"]) != chat_id:
                raise NotFoundError("Receipt not found")
            if row["status"] == "finalized":
                raise ConflictError("A finalized receipt cannot be cancelled")
            if row["status"] != "cancelled":
                await connection.execute(
                    "UPDATE receipts SET status = 'cancelled', updated_at = ? WHERE id = ?",
                    (iso_utc(utc_now()), receipt_id),
                )
        receipt = await self.get_receipt(receipt_id)
        if receipt is None:
            raise NotFoundError("Receipt not found")
        return receipt

    # ----------------------------------------------------------- participants
    async def list_participants(self, receipt_id: int) -> list[ParticipantRecord]:
        cursor = await self.connection.execute(
            "SELECT * FROM participants WHERE receipt_id = ? ORDER BY is_guest, id",
            (receipt_id,),
        )
        return [self._participant_from_row(row) for row in await cursor.fetchall()]

    async def get_participant(self, receipt_id: int, user_id: int) -> ParticipantRecord | None:
        cursor = await self.connection.execute(
            "SELECT * FROM participants WHERE receipt_id = ? AND user_id = ?",
            (receipt_id, user_id),
        )
        row = await cursor.fetchone()
        return self._participant_from_row(row) if row else None

    async def get_participant_by_id(self, participant_id: int) -> ParticipantRecord | None:
        cursor = await self.connection.execute(
            "SELECT * FROM participants WHERE id = ?", (participant_id,)
        )
        row = await cursor.fetchone()
        return self._participant_from_row(row) if row else None

    async def ensure_participant(
        self, receipt_id: int, user_id: int, display_name: str
    ) -> ParticipantRecord:
        existing = await self.get_participant(receipt_id, user_id)
        if existing is not None:
            return existing
        cursor = await self.connection.execute(
            """
            SELECT r.chat_id, m.display_name
            FROM receipts r
            JOIN chat_members m ON m.chat_id = r.chat_id AND m.user_id = ?
            WHERE r.id = ?
            """,
            (user_id, receipt_id),
        )
        row = await cursor.fetchone()
        if row is None:
            raise StorePermissionError("Only members of the receipt chat can participate")
        async with self.transaction() as connection:
            await connection.execute(
                """
                INSERT OR IGNORE INTO participants(
                    receipt_id, user_id, added_by_user_id, display_name, is_guest, created_at
                ) VALUES (?, ?, NULL, ?, 0, ?)
                """,
                (receipt_id, user_id, (row["display_name"] or display_name)[:64], iso_utc(utc_now())),
            )
        participant = await self.get_participant(receipt_id, user_id)
        if participant is None:
            raise StoreError("Participant creation failed")
        return participant

    async def add_guest_participant(
        self, receipt_id: int, *, display_name: str, added_by_user_id: int
    ) -> ParticipantRecord:
        clean_name = display_name.strip()[:40]
        if not clean_name:
            raise ValueError("Guest name cannot be empty")
        cursor = await self.connection.execute(
            """
            SELECT 1 FROM receipts r
            JOIN chat_members m ON m.chat_id = r.chat_id AND m.user_id = ?
            WHERE r.id = ?
            """,
            (added_by_user_id, receipt_id),
        )
        if await cursor.fetchone() is None:
            raise StorePermissionError("Only a member of the receipt chat can add a guest")
        cursor = await self.connection.execute(
            "SELECT COUNT(*) FROM participants WHERE receipt_id = ? AND is_guest = 1",
            (receipt_id,),
        )
        row = await cursor.fetchone()
        if int(row[0]) >= 20:
            raise ConflictError("A receipt can have at most 20 guest participants")
        async with self.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO participants(
                    receipt_id, user_id, added_by_user_id, display_name, is_guest, created_at
                ) VALUES (?, NULL, ?, ?, 1, ?)
                """,
                (receipt_id, added_by_user_id, clean_name, iso_utc(utc_now())),
            )
            participant_id = int(cursor.lastrowid)
        participant = await self.get_participant_by_id(participant_id)
        if participant is None:
            raise StoreError("Guest participant creation failed")
        return participant

    # ---------------------------------------------------------------- shares
    async def list_shares(self, receipt_id: int) -> list[ShareRecord]:
        cursor = await self.connection.execute(
            """
            SELECT s.item_id, s.participant_id
            FROM item_shares s
            JOIN receipt_items i ON i.id = s.item_id
            WHERE i.receipt_id = ?
            ORDER BY s.item_id, s.participant_id
            """,
            (receipt_id,),
        )
        return [
            ShareRecord(item_id=int(row[0]), participant_id=int(row[1]))
            for row in await cursor.fetchall()
        ]

    async def set_share(
        self, *, receipt_id: int, item_id: int, participant_id: int, selected: bool
    ) -> bool:
        cursor = await self.connection.execute(
            """
            SELECT i.receipt_id AS item_receipt, p.receipt_id AS participant_receipt
            FROM receipt_items i, participants p
            WHERE i.id = ? AND p.id = ?
            """,
            (item_id, participant_id),
        )
        row = await cursor.fetchone()
        if row is None:
            raise NotFoundError("Item or participant not found")
        if int(row["item_receipt"]) != receipt_id or int(row["participant_receipt"]) != receipt_id:
            raise StorePermissionError("Item and participant belong to another receipt")
        async with self.transaction() as connection:
            if selected:
                await connection.execute(
                    "INSERT OR IGNORE INTO item_shares(item_id, participant_id, created_at) VALUES (?, ?, ?)",
                    (item_id, participant_id, iso_utc(utc_now())),
                )
            else:
                await connection.execute(
                    "DELETE FROM item_shares WHERE item_id = ? AND participant_id = ?",
                    (item_id, participant_id),
                )
        return selected

    async def set_shares_bulk(
        self,
        *,
        receipt_id: int,
        participant_id: int,
        item_ids: Sequence[int],
        selected: bool,
    ) -> int:
        if not item_ids:
            return 0
        cursor = await self.connection.execute(
            "SELECT COUNT(*) FROM participants WHERE id = ? AND receipt_id = ?",
            (participant_id, receipt_id),
        )
        row = await cursor.fetchone()
        if row is None or int(row[0]) != 1:
            raise NotFoundError("Participant not found")
        unique_ids = sorted(set(item_ids))
        marks = ",".join("?" for _ in unique_ids)
        cursor = await self.connection.execute(
            f"SELECT COUNT(*) FROM receipt_items WHERE receipt_id = ? AND id IN ({marks})",
            (receipt_id, *unique_ids),
        )
        row = await cursor.fetchone()
        if row is None or int(row[0]) != len(unique_ids):
            raise NotFoundError("One or more items do not belong to this receipt")
        now = iso_utc(utc_now())
        async with self.transaction() as connection:
            if selected:
                await connection.executemany(
                    "INSERT OR IGNORE INTO item_shares(item_id, participant_id, created_at) VALUES (?, ?, ?)",
                    [(item_id, participant_id, now) for item_id in unique_ids],
                )
            else:
                await connection.executemany(
                    "DELETE FROM item_shares WHERE item_id = ? AND participant_id = ?",
                    [(item_id, participant_id) for item_id in unique_ids],
                )
        return len(unique_ids)

    async def participant_share_ids(self, receipt_id: int, participant_id: int) -> set[int]:
        cursor = await self.connection.execute(
            """
            SELECT s.item_id
            FROM item_shares s
            JOIN receipt_items i ON i.id = s.item_id
            WHERE i.receipt_id = ? AND s.participant_id = ?
            """,
            (receipt_id, participant_id),
        )
        return {int(row[0]) for row in await cursor.fetchall()}

    async def share_counts(self, receipt_id: int) -> dict[int, int]:
        cursor = await self.connection.execute(
            """
            SELECT s.item_id, COUNT(*) AS sharers
            FROM item_shares s
            JOIN receipt_items i ON i.id = s.item_id
            WHERE i.receipt_id = ?
            GROUP BY s.item_id
            """,
            (receipt_id,),
        )
        return {int(row["item_id"]): int(row["sharers"]) for row in await cursor.fetchall()}

    async def participant_share_counts(self, receipt_id: int) -> dict[int, int]:
        cursor = await self.connection.execute(
            """
            SELECT s.participant_id, COUNT(*) AS items
            FROM item_shares s
            JOIN receipt_items i ON i.id = s.item_id
            WHERE i.receipt_id = ?
            GROUP BY s.participant_id
            """,
            (receipt_id,),
        )
        return {int(row["participant_id"]): int(row["items"]) for row in await cursor.fetchall()}

    # ------------------------------------------------------------- allocations
    async def replace_allocations(
        self, receipt_id: int, allocations: Sequence[AllocationInput]
    ) -> list[AllocationRecord]:
        receipt = await self.get_receipt(receipt_id)
        if receipt is None:
            raise NotFoundError("Receipt not found")
        if receipt.status != "draft":
            raise ConflictError("Allocations can only be stored while the receipt is a draft")
        participant_rows = {p.id: p for p in await self.list_participants(receipt_id)}
        if not allocations:
            raise ValueError("Allocations cannot be empty")
        if len({allocation.participant_id for allocation in allocations}) != len(allocations):
            raise ValueError("Allocations must be unique per participant")
        totals = [0, 0, 0, 0]
        for allocation in allocations:
            participant = participant_rows.get(allocation.participant_id)
            if participant is None:
                raise StorePermissionError("Allocation references a participant outside this receipt")
            values = (
                allocation.subtotal_cents,
                allocation.tax_cents,
                allocation.tip_cents,
                allocation.total_cents,
            )
            if min(values) < 0:
                raise ValueError("Allocation amounts must be non-negative")
            if (
                allocation.subtotal_cents
                + allocation.tax_cents
                + allocation.tip_cents
                != allocation.total_cents
            ):
                raise ValueError("Allocation components must add up to its total")
            for index, value in enumerate(values):
                totals[index] += value
        if totals != [receipt.subtotal_cents, receipt.tax_cents, receipt.tip_cents, receipt.total_cents]:
            raise ValueError("Allocations do not match the receipt totals")
        async with self.transaction() as connection:
            await connection.execute("DELETE FROM split_allocations WHERE receipt_id = ?", (receipt_id,))
            await connection.executemany(
                """
                INSERT INTO split_allocations(
                    receipt_id, participant_id, subtotal_cents, tax_cents, tip_cents, total_cents
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        receipt_id,
                        allocation.participant_id,
                        allocation.subtotal_cents,
                        allocation.tax_cents,
                        allocation.tip_cents,
                        allocation.total_cents,
                    )
                    for allocation in allocations
                ],
            )
            await connection.execute(
                "UPDATE receipts SET status = 'ready', updated_at = ? WHERE id = ?",
                (iso_utc(utc_now()), receipt_id),
            )
        return await self.list_allocations(receipt_id)

    async def list_allocations(self, receipt_id: int) -> list[AllocationRecord]:
        cursor = await self.connection.execute(
            """
            SELECT a.id, a.receipt_id, a.participant_id, p.display_name, p.is_guest,
                   a.subtotal_cents, a.tax_cents, a.tip_cents, a.total_cents
            FROM split_allocations a
            JOIN participants p ON p.id = a.participant_id
            WHERE a.receipt_id = ?
            ORDER BY p.is_guest, a.participant_id
            """,
            (receipt_id,),
        )
        return [self._allocation_from_row(row) for row in await cursor.fetchall()]

    async def finalize_receipt(
        self,
        receipt_id: int,
        chat_id: int,
        allocations: Sequence[AllocationInput],
    ) -> FinalizedReceipt:
        """Store final allocations and post one expense to the group ledger.

        Calling this twice returns the same expense, which makes a duplicated
        confirmation callback harmless.
        """

        async with self.transaction() as connection:
            cursor = await connection.execute("SELECT * FROM receipts WHERE id = ?", (receipt_id,))
            row = await cursor.fetchone()
            if row is None or int(row["chat_id"]) != chat_id:
                raise NotFoundError("Receipt not found")
            receipt = self._receipt_from_row(row)
            if receipt.status == "cancelled":
                raise ConflictError("A cancelled receipt cannot be finalized")
            if receipt.status == "finalized":
                cursor = await connection.execute(
                    "SELECT id FROM expenses WHERE receipt_id = ?", (receipt_id,)
                )
                existing = await cursor.fetchone()
                if existing is None:
                    raise StoreError("Finalized receipt has no ledger expense")
                expense_id = int(existing[0])
            else:
                if receipt.status != "ready":
                    raise ConflictError("Finish the split before confirming")
                if receipt.has_errors:
                    raise ConflictError("Resolve receipt total warnings before confirming")
                cursor = await connection.execute(
                    "SELECT COALESCE(SUM(total_cents), 0) FROM receipt_items WHERE receipt_id = ?",
                    (receipt_id,),
                )
                item_sum = int((await cursor.fetchone())[0])
                if item_sum != receipt.subtotal_cents:
                    raise ConflictError("Item totals do not match the receipt subtotal")
                if receipt.subtotal_cents + receipt.tax_cents + receipt.tip_cents != receipt.total_cents:
                    raise ConflictError("Receipt totals do not reconcile")
                if receipt.split_mode == "items":
                    cursor = await connection.execute(
                        """
                        SELECT COUNT(*) FROM receipt_items i
                        WHERE i.receipt_id = ? AND NOT EXISTS (
                            SELECT 1 FROM item_shares s WHERE s.item_id = i.id
                        )
                        """,
                        (receipt_id,),
                    )
                    unassigned = int((await cursor.fetchone())[0])
                    if unassigned:
                        raise ConflictError("Every item must have at least one sharer")

                if not allocations:
                    raise ValueError("Final allocations cannot be empty")
                cursor = await connection.execute(
                    "SELECT * FROM participants WHERE receipt_id = ?", (receipt_id,)
                )
                participant_by_id = {
                    int(participant["id"]): self._participant_from_row(participant)
                    for participant in await cursor.fetchall()
                }
                totals = [0, 0, 0, 0]
                seen_participants: set[int] = set()
                for allocation in allocations:
                    if allocation.participant_id in seen_participants:
                        raise ValueError("Final allocations must be unique per participant")
                    seen_participants.add(allocation.participant_id)
                    participant = participant_by_id.get(allocation.participant_id)
                    if participant is None:
                        raise StorePermissionError("Allocation references an unknown participant")
                    values = (
                        allocation.subtotal_cents,
                        allocation.tax_cents,
                        allocation.tip_cents,
                        allocation.total_cents,
                    )
                    if min(values) < 0:
                        raise ValueError("Allocation amounts must be non-negative")
                    if (
                        allocation.subtotal_cents
                        + allocation.tax_cents
                        + allocation.tip_cents
                        != allocation.total_cents
                    ):
                        raise ValueError("Allocation components must add up to its total")
                    for index, value in enumerate(values):
                        totals[index] += value
                if totals != [
                    receipt.subtotal_cents,
                    receipt.tax_cents,
                    receipt.tip_cents,
                    receipt.total_cents,
                ]:
                    raise ValueError("Final allocations do not match the receipt totals")

                share_map: dict[int, int] = {}
                for allocation in allocations:
                    participant = participant_by_id[allocation.participant_id]
                    if participant.user_id is not None:
                        target_user_id = participant.user_id
                    elif participant.added_by_user_id is not None:
                        target_user_id = participant.added_by_user_id
                    else:
                        raise StoreError("Guest participant has no responsible host")
                    share_map[target_user_id] = (
                        share_map.get(target_user_id, 0) + allocation.total_cents
                    )
                if sum(share_map.values()) != receipt.total_cents:
                    raise ValueError("Ledger shares do not sum to the receipt total")

                await connection.execute(
                    "DELETE FROM split_allocations WHERE receipt_id = ?", (receipt_id,)
                )
                await connection.executemany(
                    """
                    INSERT INTO split_allocations(
                        receipt_id, participant_id, subtotal_cents, tax_cents, tip_cents, total_cents
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            receipt_id,
                            allocation.participant_id,
                            allocation.subtotal_cents,
                            allocation.tax_cents,
                            allocation.tip_cents,
                            allocation.total_cents,
                        )
                        for allocation in allocations
                    ],
                )
                now = iso_utc(utc_now())
                expense_id = await self._insert_expense(
                    connection,
                    chat_id=chat_id,
                    payer_user_id=receipt.created_by,
                    amount_cents=receipt.total_cents,
                    currency=receipt.currency,
                    note=receipt.merchant,
                    category=receipt.category,
                    spent_on=receipt.receipt_date,
                    receipt_id=receipt_id,
                    shares=share_map,
                    now=now,
                )
                await connection.execute(
                    """
                    UPDATE receipts
                    SET status = 'finalized', finalized_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, now, receipt_id),
                )
        final_receipt = await self.get_receipt(receipt_id)
        expense = await self.get_expense(expense_id)
        if final_receipt is None or expense is None:
            raise StoreError("Receipt finalization failed")
        return FinalizedReceipt(receipt=final_receipt, expense=expense)

    # -------------------------------------------------------------- expenses
    async def create_expense(
        self,
        *,
        chat_id: int,
        payer_user_id: int,
        amount_cents: int,
        currency: str,
        note: str,
        category: str,
        spent_on: date,
        shares: Sequence[tuple[int, int]],
        receipt_id: int | None = None,
    ) -> ExpenseRecord:
        if amount_cents <= 0:
            raise ValueError("Expense amount must be positive")
        aggregated: dict[int, int] = {}
        for user_id, share in shares:
            if share < 0:
                raise ValueError("Expense shares must be non-negative")
            aggregated[user_id] = aggregated.get(user_id, 0) + share
        if not aggregated or sum(aggregated.values()) != amount_cents:
            raise ValueError("Expense shares must sum to the expense amount")
        now = iso_utc(utc_now())
        async with self.transaction() as connection:
            expense_id = await self._insert_expense(
                connection,
                chat_id=chat_id,
                payer_user_id=payer_user_id,
                amount_cents=amount_cents,
                currency=currency,
                note=note,
                category=category,
                spent_on=spent_on,
                receipt_id=receipt_id,
                shares=aggregated,
                now=now,
            )
        expense = await self.get_expense(expense_id)
        if expense is None:
            raise StoreError("Expense creation failed")
        return expense

    async def _insert_expense(
        self,
        connection: aiosqlite.Connection,
        *,
        chat_id: int,
        payer_user_id: int,
        amount_cents: int,
        currency: str,
        note: str,
        category: str,
        spent_on: date,
        receipt_id: int | None,
        shares: dict[int, int],
        now: str,
    ) -> int:
        cursor = await connection.execute(
            """
            INSERT INTO expenses(
                chat_id, payer_user_id, amount_cents, currency, note, category,
                spent_on, receipt_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chat_id,
                payer_user_id,
                amount_cents,
                currency.upper(),
                note[:160],
                category,
                spent_on.isoformat(),
                receipt_id,
                now,
            ),
        )
        expense_id = int(cursor.lastrowid)
        await connection.executemany(
            "INSERT INTO expense_shares(expense_id, user_id, amount_cents) VALUES (?, ?, ?)",
            [
                (expense_id, user_id, share)
                for user_id, share in sorted(shares.items())
                if share > 0
            ],
        )
        await connection.execute(
            "UPDATE settlements SET status = 'cancelled' WHERE chat_id = ? AND status = 'pending'",
            (chat_id,),
        )
        return expense_id

    async def get_expense(self, expense_id: int) -> ExpenseRecord | None:
        cursor = await self.connection.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,))
        row = await cursor.fetchone()
        if row is None:
            return None
        share_cursor = await self.connection.execute(
            "SELECT expense_id, user_id, amount_cents FROM expense_shares WHERE expense_id = ? "
            "ORDER BY user_id",
            (expense_id,),
        )
        shares = tuple(
            ExpenseShareRecord(
                expense_id=int(share["expense_id"]),
                user_id=int(share["user_id"]),
                amount_cents=int(share["amount_cents"]),
            )
            for share in await share_cursor.fetchall()
        )
        return self._expense_from_row(row, shares)

    async def get_expense_for_receipt(self, receipt_id: int) -> ExpenseRecord | None:
        cursor = await self.connection.execute(
            "SELECT id FROM expenses WHERE receipt_id = ?", (receipt_id,)
        )
        row = await cursor.fetchone()
        return await self.get_expense(int(row[0])) if row else None

    async def list_expenses(
        self,
        chat_id: int,
        *,
        month: str | None = None,
        currency: str | None = None,
    ) -> list[ExpenseRecord]:
        clauses = ["chat_id = ?"]
        params: list[Any] = [chat_id]
        if month is not None:
            clauses.append("substr(spent_on, 1, 7) = ?")
            params.append(month)
        if currency is not None:
            clauses.append("currency = ?")
            params.append(currency.upper())
        cursor = await self.connection.execute(
            f"SELECT * FROM expenses WHERE {' AND '.join(clauses)} ORDER BY spent_on DESC, id DESC",
            tuple(params),
        )
        rows = await cursor.fetchall()
        if not rows:
            return []
        expense_ids = [int(row["id"]) for row in rows]
        marks = ",".join("?" for _ in expense_ids)
        share_cursor = await self.connection.execute(
            f"SELECT expense_id, user_id, amount_cents FROM expense_shares "
            f"WHERE expense_id IN ({marks}) ORDER BY expense_id, user_id",
            tuple(expense_ids),
        )
        shares_by_expense: dict[int, list[ExpenseShareRecord]] = {
            expense_id: [] for expense_id in expense_ids
        }
        for share in await share_cursor.fetchall():
            shares_by_expense[int(share["expense_id"])].append(
                ExpenseShareRecord(
                    expense_id=int(share["expense_id"]),
                    user_id=int(share["user_id"]),
                    amount_cents=int(share["amount_cents"]),
                )
            )
        return [
            self._expense_from_row(row, tuple(shares_by_expense[int(row["id"])]))
            for row in rows
        ]

    async def monthly_spend(
        self, chat_id: int, month: str, currency: str, *, category: str | None = None
    ) -> int:
        clauses = ["chat_id = ?", "currency = ?", "substr(spent_on, 1, 7) = ?"]
        params: list[Any] = [chat_id, currency.upper(), month]
        if category is not None:
            clauses.append("category = ?")
            params.append(category)
        cursor = await self.connection.execute(
            f"SELECT COALESCE(SUM(amount_cents), 0) FROM expenses WHERE {' AND '.join(clauses)}",
            tuple(params),
        )
        row = await cursor.fetchone()
        return int(row[0])

    async def monthly_category_totals(
        self, chat_id: int, month: str, currency: str
    ) -> list[CategoryTotal]:
        cursor = await self.connection.execute(
            """
            SELECT category, SUM(amount_cents) AS total
            FROM expenses
            WHERE chat_id = ? AND currency = ? AND substr(spent_on, 1, 7) = ?
            GROUP BY category
            ORDER BY total DESC, category
            """,
            (chat_id, currency.upper(), month),
        )
        return [
            CategoryTotal(category=row["category"], total_cents=int(row["total"]))
            for row in await cursor.fetchall()
        ]

    async def monthly_summary(self, chat_id: int, month: str, currency: str) -> MonthlySummary:
        categories = await self.monthly_category_totals(chat_id, month, currency)
        total = sum(item.total_cents for item in categories)
        cursor = await self.connection.execute(
            """
            SELECT COUNT(*) FROM receipts
            WHERE chat_id = ? AND currency = ? AND status = 'finalized'
              AND substr(receipt_date, 1, 7) = ?
            """,
            (chat_id, currency.upper(), month),
        )
        receipt_row = await cursor.fetchone()
        cursor = await self.connection.execute(
            """
            SELECT COUNT(*) FROM expenses
            WHERE chat_id = ? AND currency = ? AND substr(spent_on, 1, 7) = ?
            """,
            (chat_id, currency.upper(), month),
        )
        expense_row = await cursor.fetchone()
        return MonthlySummary(
            month=month,
            currency=currency.upper(),
            total_cents=total,
            receipt_count=int(receipt_row[0]),
            expense_count=int(expense_row[0]),
            categories=tuple(categories),
        )

    async def balance_rows(self, chat_id: int, currency: str) -> list[BalanceRow]:
        cursor = await self.connection.execute(
            """
            SELECT u.user_id, u.display_name, SUM(delta) AS net
            FROM (
                SELECT payer_user_id AS user_id, amount_cents AS delta
                FROM expenses WHERE chat_id = ? AND currency = ?
                UNION ALL
                SELECT s.user_id, -s.amount_cents
                FROM expense_shares s
                JOIN expenses e ON e.id = s.expense_id
                WHERE e.chat_id = ? AND e.currency = ?
                UNION ALL
                SELECT from_user_id, amount_cents
                FROM settlements WHERE chat_id = ? AND currency = ? AND status = 'paid'
                UNION ALL
                SELECT to_user_id, -amount_cents
                FROM settlements WHERE chat_id = ? AND currency = ? AND status = 'paid'
            ) deltas
            JOIN users u ON u.user_id = deltas.user_id
            GROUP BY u.user_id, u.display_name
            HAVING net != 0
            ORDER BY net DESC, u.user_id
            """,
            (
                chat_id,
                currency.upper(),
                chat_id,
                currency.upper(),
                chat_id,
                currency.upper(),
                chat_id,
                currency.upper(),
            ),
        )
        rows = [
            BalanceRow(
                user_id=int(row["user_id"]),
                display_name=row["display_name"],
                net_cents=int(row["net"]),
            )
            for row in await cursor.fetchall()
        ]
        if sum(row.net_cents for row in rows) != 0:
            raise StoreError("Ledger balances do not sum to zero")
        return rows

    # ------------------------------------------------------------- settlements
    async def replace_pending_settlements(
        self,
        chat_id: int,
        *,
        transfers: Sequence[tuple[int, int, int]],
        currency: str,
    ) -> list[SettlementRecord]:
        now = iso_utc(utc_now())
        async with self.transaction() as connection:
            await connection.execute(
                "UPDATE settlements SET status = 'cancelled' WHERE chat_id = ? AND status = 'pending'",
                (chat_id,),
            )
            ids = []
            for from_user_id, to_user_id, amount_cents in transfers:
                if amount_cents <= 0 or from_user_id == to_user_id:
                    raise ValueError("Settlement transfers must be positive and between different users")
                cursor = await connection.execute(
                    """
                    INSERT INTO settlements(
                        chat_id, from_user_id, to_user_id, amount_cents, currency,
                        status, note, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'pending', '', ?)
                    """,
                    (chat_id, from_user_id, to_user_id, amount_cents, currency.upper(), now),
                )
                ids.append(int(cursor.lastrowid))
            if not ids:
                return []
            marks = ",".join("?" for _ in ids)
            cursor = await connection.execute(
                f"SELECT * FROM settlements WHERE id IN ({marks}) ORDER BY id",
                tuple(ids),
            )
            return [self._settlement_from_row(row) for row in await cursor.fetchall()]

    async def list_settlements(
        self, chat_id: int, *, status: str | None = None, limit: int = 50
    ) -> list[SettlementRecord]:
        clauses = ["s.chat_id = ?"]
        params: list[Any] = [chat_id]
        if status is not None:
            clauses.append("s.status = ?")
            params.append(status)
        params.append(max(1, min(limit, 100)))
        cursor = await self.connection.execute(
            f"""
            SELECT s.*, f.display_name AS from_name, t.display_name AS to_name
            FROM settlements s
            JOIN users f ON f.user_id = s.from_user_id
            JOIN users t ON t.user_id = s.to_user_id
            WHERE {' AND '.join(clauses)}
            ORDER BY s.id DESC LIMIT ?
            """,
            tuple(params),
        )
        return [self._settlement_from_row(row) for row in await cursor.fetchall()]

    async def get_settlement(self, settlement_id: int) -> SettlementRecord | None:
        cursor = await self.connection.execute(
            """
            SELECT s.*, f.display_name AS from_name, t.display_name AS to_name
            FROM settlements s
            JOIN users f ON f.user_id = s.from_user_id
            JOIN users t ON t.user_id = s.to_user_id
            WHERE s.id = ?
            """,
            (settlement_id,),
        )
        row = await cursor.fetchone()
        return self._settlement_from_row(row) if row else None

    async def mark_settlement_paid(
        self,
        settlement_id: int,
        *,
        chat_id: int,
        actor_user_id: int,
        paid_at: datetime | None = None,
    ) -> tuple[SettlementRecord, bool]:
        async with self.transaction() as connection:
            cursor = await connection.execute(
                "SELECT * FROM settlements WHERE id = ?", (settlement_id,)
            )
            row = await cursor.fetchone()
            if row is None or int(row["chat_id"]) != chat_id:
                raise NotFoundError("Settlement not found")
            if actor_user_id not in (int(row["from_user_id"]), int(row["to_user_id"])):
                raise StorePermissionError("Only the two parties can mark this settlement paid")
            if row["status"] == "paid":
                already_paid = True
            elif row["status"] != "pending":
                raise ConflictError("This settlement is no longer pending")
            else:
                already_paid = False
                await connection.execute(
                    "UPDATE settlements SET status = 'paid', paid_at = ? WHERE id = ? AND status = 'pending'",
                    (iso_utc(paid_at or utc_now()), settlement_id),
                )
        settlement = await self.get_settlement(settlement_id)
        if settlement is None:
            raise NotFoundError("Settlement not found")
        return settlement, not already_paid

    async def cancel_pending_settlements(self, chat_id: int) -> int:
        async with self.transaction() as connection:
            cursor = await connection.execute(
                "UPDATE settlements SET status = 'cancelled' WHERE chat_id = ? AND status = 'pending'",
                (chat_id,),
            )
            return int(cursor.rowcount)

    # ---------------------------------------------------------------- budgets
    async def upsert_budget(
        self, chat_id: int, category: str, monthly_limit_cents: int
    ) -> BudgetRecord:
        if monthly_limit_cents <= 0:
            raise ValueError("Budget limit must be positive")
        now = iso_utc(utc_now())
        async with self.transaction() as connection:
            await connection.execute(
                """
                INSERT INTO budgets(chat_id, category, monthly_limit_cents, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, category) DO UPDATE SET
                    monthly_limit_cents = excluded.monthly_limit_cents,
                    updated_at = excluded.updated_at
                """,
                (chat_id, category, monthly_limit_cents, now, now),
            )
        budget = await self.get_budget(chat_id, category)
        if budget is None:
            raise StoreError("Budget creation failed")
        return budget

    async def get_budget(self, chat_id: int, category: str) -> BudgetRecord | None:
        cursor = await self.connection.execute(
            "SELECT * FROM budgets WHERE chat_id = ? AND category = ?", (chat_id, category)
        )
        row = await cursor.fetchone()
        return self._budget_from_row(row) if row else None

    async def list_budgets(self, chat_id: int) -> list[BudgetRecord]:
        cursor = await self.connection.execute(
            "SELECT * FROM budgets WHERE chat_id = ? ORDER BY category", (chat_id,)
        )
        return [self._budget_from_row(row) for row in await cursor.fetchall()]

    async def delete_budget(self, chat_id: int, category: str) -> bool:
        async with self.transaction() as connection:
            cursor = await connection.execute(
                "DELETE FROM budgets WHERE chat_id = ? AND category = ?", (chat_id, category)
            )
            return cursor.rowcount > 0

    async def list_chat_ids_with_budgets(self) -> list[int]:
        cursor = await self.connection.execute("SELECT DISTINCT chat_id FROM budgets ORDER BY chat_id")
        return [int(row[0]) for row in await cursor.fetchall()]

    async def record_budget_alert(
        self, chat_id: int, category: str, month: str, level: str
    ) -> bool:
        if level not in {"warning", "exceeded"}:
            raise ValueError("Unsupported budget alert level")
        async with self.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT OR IGNORE INTO budget_alerts(chat_id, category, month, level, sent_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (chat_id, category, month, level, iso_utc(utc_now())),
            )
            return cursor.rowcount > 0

    async def list_budget_alerts(self, chat_id: int) -> list[tuple[str, str, str]]:
        cursor = await self.connection.execute(
            "SELECT category, month, level FROM budget_alerts WHERE chat_id = ? ORDER BY sent_at",
            (chat_id,),
        )
        return [(row["category"], row["month"], row["level"]) for row in await cursor.fetchall()]

    # ---------------------------------------------------------------- exports
    async def create_export_job(
        self,
        *,
        chat_id: int,
        user_id: int,
        kind: str,
        month: str,
        file_name: str,
    ) -> ExportJobRecord:
        if kind not in {"xlsx", "csv"}:
            raise ValueError("Unsupported export kind")
        now = iso_utc(utc_now())
        async with self.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO export_jobs(
                    chat_id, user_id, kind, month, status, file_name, row_count, created_at
                ) VALUES (?, ?, ?, ?, 'running', ?, 0, ?)
                """,
                (chat_id, user_id, kind, month, file_name, now),
            )
            job_id = int(cursor.lastrowid)
        job = await self.get_export_job(job_id)
        if job is None:
            raise StoreError("Export job creation failed")
        return job

    async def complete_export_job(self, job_id: int, row_count: int) -> None:
        async with self.transaction() as connection:
            await connection.execute(
                "UPDATE export_jobs SET status = 'completed', row_count = ?, completed_at = ? "
                "WHERE id = ?",
                (row_count, iso_utc(utc_now()), job_id),
            )

    async def fail_export_job(self, job_id: int, message: str) -> None:
        async with self.transaction() as connection:
            await connection.execute(
                "UPDATE export_jobs SET status = 'failed', error_message = ?, completed_at = ? "
                "WHERE id = ?",
                (message[:200], iso_utc(utc_now()), job_id),
            )

    async def get_export_job(self, job_id: int) -> ExportJobRecord | None:
        cursor = await self.connection.execute("SELECT * FROM export_jobs WHERE id = ?", (job_id,))
        row = await cursor.fetchone()
        return self._export_job_from_row(row) if row else None

    async def list_export_jobs(self, chat_id: int, *, limit: int = 10) -> list[ExportJobRecord]:
        cursor = await self.connection.execute(
            "SELECT * FROM export_jobs WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
            (chat_id, max(1, min(limit, 50))),
        )
        return [self._export_job_from_row(row) for row in await cursor.fetchall()]

    async def export_dataset(self, chat_id: int, month: str, currency: str) -> ExportDataset:
        chat = await self.get_chat(chat_id)
        if chat is None:
            raise NotFoundError("Chat not found")
        cursor = await self.connection.execute(
            """
            SELECT * FROM receipts
            WHERE chat_id = ? AND currency = ? AND status = 'finalized'
              AND substr(receipt_date, 1, 7) = ?
            ORDER BY receipt_date, id
            """,
            (chat_id, currency.upper(), month),
        )
        receipts = tuple(self._receipt_from_row(row) for row in await cursor.fetchall())
        receipt_ids = [receipt.id for receipt in receipts]
        items: list[ExportItem] = []
        allocations: list[ExportAllocation] = []
        if receipt_ids:
            marks = ",".join("?" for _ in receipt_ids)
            cursor = await self.connection.execute(
                f"""
                SELECT i.*, r.merchant, r.receipt_date
                FROM receipt_items i
                JOIN receipts r ON r.id = i.receipt_id
                WHERE i.receipt_id IN ({marks})
                ORDER BY r.receipt_date, r.id, i.position
                """,
                tuple(receipt_ids),
            )
            for row in await cursor.fetchall():
                items.append(
                    ExportItem(
                        receipt_id=int(row["receipt_id"]),
                        merchant=row["merchant"],
                        receipt_date=parse_date(row["receipt_date"]),
                        name=row["name"],
                        quantity_milli=int(row["quantity_milli"]),
                        unit_price_cents=int(row["unit_price_cents"]),
                        total_cents=int(row["total_cents"]),
                    )
                )
            cursor = await self.connection.execute(
                f"""
                SELECT a.*, r.merchant, p.display_name, p.is_guest
                FROM split_allocations a
                JOIN receipts r ON r.id = a.receipt_id
                JOIN participants p ON p.id = a.participant_id
                WHERE a.receipt_id IN ({marks})
                ORDER BY r.receipt_date, r.id, p.is_guest, a.participant_id
                """,
                tuple(receipt_ids),
            )
            for row in await cursor.fetchall():
                allocations.append(
                    ExportAllocation(
                        receipt_id=int(row["receipt_id"]),
                        merchant=row["merchant"],
                        participant_name=row["display_name"],
                        is_guest=bool(row["is_guest"]),
                        subtotal_cents=int(row["subtotal_cents"]),
                        tax_cents=int(row["tax_cents"]),
                        tip_cents=int(row["tip_cents"]),
                        total_cents=int(row["total_cents"]),
                    )
                )

        cursor = await self.connection.execute(
            """
            SELECT s.*, f.display_name AS from_name, t.display_name AS to_name
            FROM settlements s
            JOIN users f ON f.user_id = s.from_user_id
            JOIN users t ON t.user_id = s.to_user_id
            WHERE s.chat_id = ? AND s.currency = ? AND s.status = 'paid'
              AND substr(s.paid_at, 1, 7) = ?
            ORDER BY s.paid_at, s.id
            """,
            (chat_id, currency.upper(), month),
        )
        settlements = tuple(self._settlement_from_row(row) for row in await cursor.fetchall())

        categories = await self.monthly_category_totals(chat_id, month, currency)
        total = sum(item.total_cents for item in categories)
        cursor = await self.connection.execute(
            """
            SELECT COUNT(*) FROM expenses
            WHERE chat_id = ? AND currency = ? AND substr(spent_on, 1, 7) = ?
            """,
            (chat_id, currency.upper(), month),
        )
        count_row = await cursor.fetchone()
        return ExportDataset(
            chat_id=chat_id,
            chat_title=chat.title or "Chat",
            month=month,
            currency=currency.upper(),
            receipts=receipts,
            items=tuple(items),
            allocations=tuple(allocations),
            settlements=settlements,
            category_totals=tuple(categories),
            total_cents=total,
            expense_count=int(count_row[0]),
            receipt_count=len(receipts),
        )

    # ------------------------------------------------------------- row helpers
    @staticmethod
    def _user_from_row(row: aiosqlite.Row) -> UserRecord:
        return UserRecord(
            user_id=int(row["user_id"]),
            username=row["username"],
            display_name=row["display_name"],
            created_at=parse_utc(row["created_at"]),
            updated_at=parse_utc(row["updated_at"]),
        )

    @staticmethod
    def _chat_from_row(row: aiosqlite.Row) -> ChatRecord:
        return ChatRecord(
            chat_id=int(row["chat_id"]),
            title=row["title"],
            chat_type=row["chat_type"],
            created_at=parse_utc(row["created_at"]),
        )

    @staticmethod
    def _member_from_row(row: aiosqlite.Row) -> MemberRecord:
        return MemberRecord(
            chat_id=int(row["chat_id"]),
            user_id=int(row["user_id"]),
            display_name=row["display_name"],
            joined_at=parse_utc(row["joined_at"]),
        )

    @staticmethod
    def _receipt_from_row(row: aiosqlite.Row) -> ReceiptRecord:
        raw_issues = json.loads(row["parse_notes"] or "[]")
        issues = tuple(
            ReceiptIssue(
                code=str(issue.get("code", "unknown")),
                message=str(issue.get("message", "")),
                severity=str(issue.get("severity", "warning")),
            )
            for issue in raw_issues
            if isinstance(issue, dict)
        )
        return ReceiptRecord(
            id=int(row["id"]),
            chat_id=int(row["chat_id"]),
            created_by=int(row["created_by"]),
            merchant=row["merchant"],
            receipt_date=parse_date(row["receipt_date"]),
            currency=row["currency"],
            subtotal_cents=int(row["subtotal_cents"]),
            tax_cents=int(row["tax_cents"]),
            tip_cents=int(row["tip_cents"]),
            total_cents=int(row["total_cents"]),
            status=row["status"],
            category=row["category"],
            split_mode=row["split_mode"],
            source=row["source"],
            parse_issues=issues,
            created_at=parse_utc(row["created_at"]),
            updated_at=parse_utc(row["updated_at"]),
            finalized_at=parse_utc(row["finalized_at"]) if row["finalized_at"] else None,
        )

    @staticmethod
    def _item_from_row(row: aiosqlite.Row) -> ItemRecord:
        return ItemRecord(
            id=int(row["id"]),
            receipt_id=int(row["receipt_id"]),
            position=int(row["position"]),
            name=row["name"],
            quantity_milli=int(row["quantity_milli"]),
            unit_price_cents=int(row["unit_price_cents"]),
            total_cents=int(row["total_cents"]),
        )

    @staticmethod
    def _participant_from_row(row: aiosqlite.Row) -> ParticipantRecord:
        return ParticipantRecord(
            id=int(row["id"]),
            receipt_id=int(row["receipt_id"]),
            user_id=int(row["user_id"]) if row["user_id"] is not None else None,
            display_name=row["display_name"],
            is_guest=bool(row["is_guest"]),
            added_by_user_id=int(row["added_by_user_id"]) if row["added_by_user_id"] is not None else None,
            created_at=parse_utc(row["created_at"]),
        )

    @staticmethod
    def _allocation_from_row(row: aiosqlite.Row) -> AllocationRecord:
        return AllocationRecord(
            id=int(row["id"]),
            receipt_id=int(row["receipt_id"]),
            participant_id=int(row["participant_id"]),
            display_name=row["display_name"],
            is_guest=bool(row["is_guest"]),
            subtotal_cents=int(row["subtotal_cents"]),
            tax_cents=int(row["tax_cents"]),
            tip_cents=int(row["tip_cents"]),
            total_cents=int(row["total_cents"]),
        )

    @staticmethod
    def _expense_from_row(row: aiosqlite.Row, shares: tuple[ExpenseShareRecord, ...]) -> ExpenseRecord:
        return ExpenseRecord(
            id=int(row["id"]),
            chat_id=int(row["chat_id"]),
            payer_user_id=int(row["payer_user_id"]),
            amount_cents=int(row["amount_cents"]),
            currency=row["currency"],
            note=row["note"],
            category=row["category"],
            spent_on=parse_date(row["spent_on"]),
            receipt_id=int(row["receipt_id"]) if row["receipt_id"] is not None else None,
            created_at=parse_utc(row["created_at"]),
            shares=shares,
        )

    @staticmethod
    def _settlement_from_row(row: aiosqlite.Row) -> SettlementRecord:
        keys = row.keys()
        return SettlementRecord(
            id=int(row["id"]),
            chat_id=int(row["chat_id"]),
            from_user_id=int(row["from_user_id"]),
            to_user_id=int(row["to_user_id"]),
            amount_cents=int(row["amount_cents"]),
            currency=row["currency"],
            status=row["status"],
            note=row["note"],
            created_at=parse_utc(row["created_at"]),
            paid_at=parse_utc(row["paid_at"]) if row["paid_at"] else None,
            from_display_name=row["from_name"] if "from_name" in keys else "",
            to_display_name=row["to_name"] if "to_name" in keys else "",
        )

    @staticmethod
    def _budget_from_row(row: aiosqlite.Row) -> BudgetRecord:
        return BudgetRecord(
            id=int(row["id"]),
            chat_id=int(row["chat_id"]),
            category=row["category"],
            monthly_limit_cents=int(row["monthly_limit_cents"]),
            created_at=parse_utc(row["created_at"]),
            updated_at=parse_utc(row["updated_at"]),
        )

    @staticmethod
    def _export_job_from_row(row: aiosqlite.Row) -> ExportJobRecord:
        return ExportJobRecord(
            id=int(row["id"]),
            chat_id=int(row["chat_id"]),
            user_id=int(row["user_id"]),
            kind=row["kind"],
            month=row["month"],
            status=row["status"],
            file_name=row["file_name"],
            row_count=int(row["row_count"]),
            created_at=parse_utc(row["created_at"]),
            completed_at=parse_utc(row["completed_at"]) if row["completed_at"] else None,
            error_message=row["error_message"],
        )
