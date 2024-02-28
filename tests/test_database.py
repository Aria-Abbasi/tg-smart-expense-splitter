"""Persistence, transaction, ledger, and migration tests."""

from __future__ import annotations

from datetime import UTC, date, datetime

import aiosqlite
import pytest

from db.models import AllocationInput
from db.store import (
    NotFoundError,
    Store,
    StorePermissionError,
)
from tests.conftest import seed_group, seed_receipt


async def _owner_participant(store: Store, receipt_id: int):
    participants = await store.list_participants(receipt_id)
    return next(item for item in participants if item.user_id == 1)


async def _assign_all(store: Store, receipt_id: int, participant_id: int) -> None:
    for item in await store.get_receipt_items(receipt_id):
        await store.set_share(
            receipt_id=receipt_id,
            item_id=item.id,
            participant_id=participant_id,
            selected=True,
        )


def _full_allocation(participant_id: int) -> AllocationInput:
    return AllocationInput(
        participant_id=participant_id,
        subtotal_cents=2475,
        tax_cents=223,
        tip_cents=400,
        total_cents=3098,
    )


async def test_pragmas_and_idempotent_schema(tmp_path) -> None:
    database = Store(tmp_path / "schema.db")
    await database.connect()
    try:
        cursor = await database.connection.execute("PRAGMA journal_mode")
        assert (await cursor.fetchone())[0].lower() == "wal"
        cursor = await database.connection.execute("PRAGMA foreign_keys")
        assert int((await cursor.fetchone())[0]) == 1
        cursor = await database.connection.execute("PRAGMA busy_timeout")
        assert int((await cursor.fetchone())[0]) == 5000
        await database.initialize()
        await database.initialize()
        assert await database.schema_version() == 1
        cursor = await database.connection.execute("SELECT COUNT(*) FROM schema_migrations")
        assert int((await cursor.fetchone())[0]) == 1
    finally:
        await database.close()


async def test_transaction_rolls_back(store: Store) -> None:
    with pytest.raises(RuntimeError):
        async with store.transaction() as connection:
            await connection.execute(
                "INSERT INTO chats(chat_id, title, chat_type, created_at) VALUES (?, ?, ?, ?)",
                (777, "Rollback", "group", "2024-01-01T00:00:00+00:00"),
            )
            raise RuntimeError("boom")
    assert await store.get_chat(777) is None


async def test_foreign_keys_are_enforced(store: Store) -> None:
    with pytest.raises(aiosqlite.IntegrityError):
        await store.connection.execute(
            """
            INSERT INTO receipt_items(
                receipt_id, position, name, quantity_milli, unit_price_cents, total_cents
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (999999, 1, "orphan", 1000, 100, 100),
        )
    await store.connection.rollback()


async def test_register_activity_is_idempotent(store: Store) -> None:
    await seed_group(store, ((1, "Aria"), (2, "Sam")))
    await store.register_activity(
        chat_id=-1001,
        chat_type="supergroup",
        chat_title="Renamed Group",
        user_id=1,
        username="aria2",
        display_name="Aria Updated",
    )
    members = await store.list_members(-1001)
    assert len(members) == 2
    assert next(member for member in members if member.user_id == 1).display_name == "Aria Updated"
    chat = await store.get_chat(-1001)
    assert chat is not None and chat.title == "Renamed Group"
    assert await store.get_member(-1001, 999) is None


async def test_receipt_creation_and_chat_scoping(store: Store) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    assert receipt.status == "draft"
    assert receipt.currency == "USD"
    assert len(await store.get_receipt_items(receipt.id)) == 3
    assert len(await store.list_participants(receipt.id)) == 3
    assert await store.get_receipt_for_chat(receipt.id, -1001) is not None
    assert await store.get_receipt_for_chat(receipt.id, -2002) is None
    assert await store.count_receipts(-1001) == 1
    for item in await store.get_receipt_items(receipt.id):
        assert item.quantity_milli == 1000


async def test_share_toggle_is_desired_state_idempotent(store: Store) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    owner = await _owner_participant(store, receipt.id)
    item = (await store.get_receipt_items(receipt.id))[0]
    assert await store.set_share(
        receipt_id=receipt.id, item_id=item.id, participant_id=owner.id, selected=True
    )
    assert await store.set_share(
        receipt_id=receipt.id, item_id=item.id, participant_id=owner.id, selected=True
    )
    shares = await store.list_shares(receipt.id)
    assert len(shares) == 1
    await store.set_share(
        receipt_id=receipt.id, item_id=item.id, participant_id=owner.id, selected=False
    )
    await store.set_share(
        receipt_id=receipt.id, item_id=item.id, participant_id=owner.id, selected=False
    )
    assert await store.list_shares(receipt.id) == []


async def test_cross_receipt_share_is_rejected(store: Store) -> None:
    await seed_group(store)
    first = await seed_receipt(store)
    second = await seed_receipt(store)
    first_owner = await _owner_participant(store, first.id)
    second_item = (await store.get_receipt_items(second.id))[0]
    with pytest.raises(StorePermissionError):
        await store.set_share(
            receipt_id=first.id,
            item_id=second_item.id,
            participant_id=first_owner.id,
            selected=True,
        )


async def test_finalize_creates_one_expense_and_is_idempotent(store: Store) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    owner = await _owner_participant(store, receipt.id)
    await _assign_all(store, receipt.id, owner.id)
    allocation = _full_allocation(owner.id)
    await store.replace_allocations(receipt.id, [allocation])
    finalized = await store.finalize_receipt(receipt.id, -1001, [allocation])
    assert finalized.receipt.status == "finalized"
    assert finalized.expense.amount_cents == 3098
    assert finalized.expense.payer_user_id == 1
    assert len(finalized.expense.shares) == 1
    assert finalized.expense.shares[0].user_id == 1
    assert sum(share.amount_cents for share in finalized.expense.shares) == 3098
    duplicate = await store.finalize_receipt(receipt.id, -1001, [allocation])
    assert duplicate.expense.id == finalized.expense.id
    assert len(await store.list_expenses(-1001)) == 1
    assert await store.balance_rows(-1001, "USD") == []


async def test_guest_share_is_covered_by_host(store: Store) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    owner = await _owner_participant(store, receipt.id)
    guest = await store.add_guest_participant(
        receipt.id, display_name="Jordan", added_by_user_id=1
    )
    items = await store.get_receipt_items(receipt.id)
    await store.set_share(
        receipt_id=receipt.id, item_id=items[0].id, participant_id=owner.id, selected=True
    )
    await store.set_share(
        receipt_id=receipt.id, item_id=items[1].id, participant_id=owner.id, selected=True
    )
    await store.set_share(
        receipt_id=receipt.id, item_id=items[2].id, participant_id=guest.id, selected=True
    )
    owner_allocation = AllocationInput(
        participant_id=owner.id,
        subtotal_cents=1325,
        tax_cents=123,
        tip_cents=200,
        total_cents=1648,
    )
    guest_allocation = AllocationInput(
        participant_id=guest.id,
        subtotal_cents=1150,
        tax_cents=100,
        tip_cents=200,
        total_cents=1450,
    )
    await store.replace_allocations(receipt.id, [owner_allocation, guest_allocation])
    finalized = await store.finalize_receipt(
        receipt.id, -1001, [owner_allocation, guest_allocation]
    )
    shares = {share.user_id: share.amount_cents for share in finalized.expense.shares}
    assert shares[1] == 3098
    assert 1 in shares


async def test_balance_and_settlement_lifecycle(store: Store) -> None:
    await seed_group(store)
    await store.create_expense(
        chat_id=-1001,
        payer_user_id=1,
        amount_cents=1000,
        currency="USD",
        note="Dinner",
        category="dining",
        spent_on=date(2024, 2, 10),
        shares=[(1, 500), (2, 500)],
    )
    balances = await store.balance_rows(-1001, "USD")
    assert [(row.user_id, row.net_cents) for row in balances] == [(1, 500), (2, -500)]
    pending = await store.replace_pending_settlements(
        -1001, transfers=[(2, 1, 500)], currency="USD"
    )
    assert pending[0].status == "pending"
    assert await store.count_receipts(-1001) == 0
    paid, changed = await store.mark_settlement_paid(
        pending[0].id,
        chat_id=-1001,
        actor_user_id=2,
        paid_at=datetime(2024, 2, 28, 12, 0, tzinfo=UTC),
    )
    assert changed is True and paid.status == "paid"
    assert await store.balance_rows(-1001, "USD") == []
    duplicate, changed_again = await store.mark_settlement_paid(
        pending[0].id, chat_id=-1001, actor_user_id=2
    )
    assert duplicate.id == paid.id
    assert changed_again is False
    with pytest.raises(StorePermissionError):
        await store.mark_settlement_paid(
            pending[0].id, chat_id=-1001, actor_user_id=3
        )


async def test_new_expense_cancels_pending_settlements(store: Store) -> None:
    await seed_group(store)
    await store.replace_pending_settlements(-1001, transfers=[(2, 1, 500)], currency="USD")
    await store.create_expense(
        chat_id=-1001,
        payer_user_id=1,
        amount_cents=600,
        currency="USD",
        note="Taxi",
        category="transport",
        spent_on=date(2024, 2, 11),
        shares=[(1, 300), (2, 300)],
    )
    assert await store.list_settlements(-1001, status="pending") == []


async def test_budget_crud_and_alerts(store: Store) -> None:
    await seed_group(store)
    budget = await store.upsert_budget(-1001, "dining", 5000)
    assert budget.monthly_limit_cents == 5000
    updated = await store.upsert_budget(-1001, "dining", 6000)
    assert updated.monthly_limit_cents == 6000
    assert len(await store.list_budgets(-1001)) == 1
    assert await store.record_budget_alert(-1001, "dining", "2024-02", "warning") is True
    assert await store.record_budget_alert(-1001, "dining", "2024-02", "warning") is False
    assert ("dining", "2024-02", "warning") in await store.list_budget_alerts(-1001)
    assert await store.delete_budget(-1001, "dining") is True
    assert await store.delete_budget(-1001, "dining") is False


async def test_history_pagination_and_export_dataset(store: Store) -> None:
    await seed_group(store)
    for _ in range(7):
        await seed_receipt(store)
    first_page = await store.list_receipts(-1001, limit=3, offset=0)
    second_page = await store.list_receipts(-1001, limit=3, offset=3)
    assert len(first_page) == 3 and len(second_page) == 3
    assert {receipt.id for receipt in first_page}.isdisjoint({receipt.id for receipt in second_page})
    assert await store.count_receipts(-1001) == 7
    dataset = await store.export_dataset(-1001, "2024-02", "USD")
    assert dataset.receipt_count == 0
    assert dataset.chat_title == "Test Group"


async def test_reopen_and_cancel_receipt(store: Store) -> None:
    await seed_group(store)
    receipt = await seed_receipt(store)
    owner = await _owner_participant(store, receipt.id)
    await _assign_all(store, receipt.id, owner.id)
    allocation = _full_allocation(owner.id)
    await store.replace_allocations(receipt.id, [allocation])
    reopened = await store.reopen_receipt(receipt.id, -1001)
    assert reopened.status == "draft"
    assert await store.list_allocations(receipt.id) == []
    cancelled = await store.cancel_receipt(receipt.id, -1001)
    assert cancelled.status == "cancelled"
    with pytest.raises(NotFoundError):
        await store.cancel_receipt(receipt.id, -2002)


async def test_database_survives_reconnect(tmp_path) -> None:
    path = tmp_path / "persistent.db"
    first = Store(path)
    await first.connect()
    await first.initialize()
    await seed_group(first)
    receipt = await seed_receipt(first)
    await first.close()

    second = Store(path)
    await second.connect()
    await second.initialize()
    try:
        loaded = await second.get_receipt(receipt.id)
        assert loaded is not None and loaded.merchant == "Blue Bottle Coffee"
        assert len(await second.get_receipt_items(receipt.id)) == 3
    finally:
        await second.close()
