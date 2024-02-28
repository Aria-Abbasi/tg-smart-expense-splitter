"""XLSX, CSV, and report-card rendering tests."""

from __future__ import annotations

import io
import re
import zipfile
from datetime import UTC, datetime

import pytest
from openpyxl import load_workbook

from db.models import AllocationInput
from db.store import Store
from finance.budgets import evaluate_budget
from finance.money import MoneyError
from finance.reports import (
    build_csv_zip,
    build_report_card,
    build_xlsx,
    export_filename,
    split_html_chunks,
)
from tests.conftest import seed_group, seed_receipt


async def _dataset(store: Store):
    await seed_group(store)
    receipt = await seed_receipt(store)
    participants = await store.list_participants(receipt.id)
    owner = next(item for item in participants if item.user_id == 1)
    items = await store.get_receipt_items(receipt.id)
    for item in items:
        await store.set_share(
            receipt_id=receipt.id,
            item_id=item.id,
            participant_id=owner.id,
            selected=True,
        )
    allocation = AllocationInput(
        participant_id=owner.id,
        subtotal_cents=2475,
        tax_cents=223,
        tip_cents=400,
        total_cents=3098,
    )
    await store.replace_allocations(receipt.id, [allocation])
    await store.finalize_receipt(receipt.id, -1001, [allocation])
    await store.replace_pending_settlements(
        -1001,
        transfers=[(2, 1, 500)],
        currency="USD",
    )
    settlement = (await store.list_settlements(-1001, status="pending"))[0]
    await store.mark_settlement_paid(
        settlement.id,
        chat_id=-1001,
        actor_user_id=2,
        paid_at=datetime(2024, 2, 28, 12, 0, tzinfo=UTC),
    )
    return await store.export_dataset(-1001, "2024-02", "USD")


async def test_xlsx_contains_all_sheets_and_values(store: Store) -> None:
    dataset = await _dataset(store)
    payload = build_xlsx(dataset)
    assert payload.startswith(b"PK")
    workbook = load_workbook(io.BytesIO(payload), data_only=False)
    assert workbook.sheetnames == ["Summary", "Receipts", "Items", "Splits", "Settlements"]
    summary = workbook["Summary"]
    assert "Expense report" in summary["A1"].value
    assert summary["A5"].value == "Category"
    assert summary["A6"].value == "Dining"
    assert float(summary["B6"].value) == pytest.approx(30.98)
    assert str(summary["B7"].value).startswith("=SUM(")
    receipts = workbook["Receipts"]
    assert receipts["A1"].value == "Receipt ID"
    assert receipts["C2"].value == "Blue Bottle Coffee"
    assert float(receipts["I2"].value) == pytest.approx(30.98)
    assert receipts.freeze_panes == "A2"
    items = workbook["Items"]
    assert items["D2"].value == "Latte"
    assert float(items["G2"].value) == pytest.approx(9.00)
    splits = workbook["Splits"]
    assert splits["C2"].value == "Aria"
    settlements = workbook["Settlements"]
    assert settlements["B2"].value == "Sam"
    assert settlements["C2"].value == "Aria"
    assert float(settlements["D2"].value) == pytest.approx(5.00)


async def test_csv_zip_contains_equivalent_tables(store: Store) -> None:
    dataset = await _dataset(store)
    payload = build_csv_zip(dataset)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert sorted(archive.namelist()) == [
            "items.csv",
            "receipts.csv",
            "settlements.csv",
            "splits.csv",
            "summary.csv",
        ]
        summary = archive.read("summary.csv").decode("utf-8")
        items = archive.read("items.csv").decode("utf-8")
        settlements = archive.read("settlements.csv").decode("utf-8")
    assert "Dining,30.98,USD" in summary
    assert "Latte" in items
    assert "9.00" in items
    assert "Sam" in settlements
    assert "paid" in settlements


def test_html_chunking_preserves_content_and_tags() -> None:
    lines = [f"<b>Line {index}</b>: participant name {index}" for index in range(400)]
    text = "<b>Header</b>\n" + "\n".join(lines)
    chunks = split_html_chunks(text, limit=500)
    assert len(chunks) > 1
    assert all(len(chunk) <= 500 for chunk in chunks)
    for chunk in chunks:
        assert chunk.count("<b>") == chunk.count("</b>")
    stripped = re.sub(r"<[^>]+>", "", "".join(chunks))
    assert "Line 399" in stripped
    assert stripped.count("participant name") == 400


async def test_report_card_and_filename(store: Store) -> None:
    dataset = await _dataset(store)
    assert dataset.month == "2024-02"
    summary = await store.monthly_summary(-1001, "2024-02", "USD")
    status = evaluate_budget("dining", 2000, summary.total_cents)
    card = build_report_card(summary, chat_title="Test Group", budgets=[status])
    assert "Report: February 2024" in card
    assert "Dining" in card
    assert "80" in card or "exceeded" in card.lower()
    assert export_filename("2024-02", "xlsx") == "expenses-2024-02.xlsx"
    assert export_filename("2024-02", "csv") == "expenses-2024-02.zip"
    with pytest.raises(ValueError):
        export_filename("2024-02", "pdf")
    with pytest.raises(MoneyError):
        export_filename("../../outside", "xlsx")
