"""XLSX/CSV exports, Telegram report cards, and safe HTML chunking."""

from __future__ import annotations

import csv
import html
import io
import re
import zipfile
from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from db.models import ExportDataset, MonthlySummary
from finance.budgets import BudgetStatus, format_budget_line
from finance.categories import category_label
from finance.money import format_amount, format_cents, format_month, parse_month

REPORT_CHUNK_LIMIT = 3800
_TAG_NAME_RE = re.compile(r"</?\s*([A-Za-z][A-Za-z0-9]*)")


def _money(cents: int) -> Decimal:
    return Decimal(cents) / Decimal(100)


def _write_header(sheet, headers: list[str]) -> None:
    for index, header in enumerate(headers, start=1):
        cell = sheet.cell(row=1, column=index, value=header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.alignment = Alignment(vertical="center")
    sheet.freeze_panes = "A2"


def _autosize(sheet) -> None:
    for column in sheet.columns:
        length = 0
        letter = get_column_letter(column[0].column)
        for cell in column:
            if cell.value is None:
                continue
            length = max(length, len(str(cell.value)))
        sheet.column_dimensions[letter].width = min(max(10, length + 2), 42)


def _money_cell(sheet, row: int, column: int, cents: int) -> None:
    cell = sheet.cell(row=row, column=column, value=_money(cents))
    cell.number_format = "#,##0.00"


def build_xlsx(dataset: ExportDataset) -> bytes:
    """Build a five-sheet workbook with formatted totals and filters."""

    workbook = Workbook()
    workbook.properties.title = f"Expense report {dataset.month}"
    workbook.properties.creator = "Smart Expense Splitter"

    summary = workbook.active
    summary.title = "Summary"
    summary["A1"] = f"Expense report: {dataset.chat_title}"
    summary["A1"].font = Font(bold=True, size=14)
    summary["A2"] = f"Month: {format_month(dataset.month)}"
    summary["A3"] = f"Currency: {dataset.currency}"
    summary["A4"] = "Category totals include scanned receipts and manual group expenses."
    summary["A5"] = "Category"
    summary["B5"] = "Amount"
    for cell in (summary["A5"], summary["B5"]):
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
    row = 6
    for category in dataset.category_totals:
        summary.cell(row=row, column=1, value=category_label(category.category))
        _money_cell(summary, row, 2, category.total_cents)
        row += 1
    total_row = row
    summary.cell(row=total_row, column=1, value="Total")
    summary.cell(row=total_row, column=2, value=f"=SUM(B6:B{total_row - 1})" if total_row > 6 else 0)
    summary.cell(row=total_row, column=2).number_format = "#,##0.00"
    summary.cell(row=total_row, column=1).font = Font(bold=True)
    summary.cell(row=total_row, column=2).font = Font(bold=True)
    summary.cell(row=total_row + 2, column=1, value="Scanned receipts")
    summary.cell(row=total_row + 2, column=2, value=dataset.receipt_count)
    summary.cell(row=total_row + 3, column=1, value="Ledger expenses")
    summary.cell(row=total_row + 3, column=2, value=dataset.expense_count)
    summary.cell(row=total_row + 5, column=1, value="Generated")
    summary.cell(row=total_row + 5, column=2, value=date.today().isoformat())
    summary.freeze_panes = "A6"
    _autosize(summary)

    receipts = workbook.create_sheet("Receipts")
    receipt_headers = [
        "Receipt ID",
        "Date",
        "Merchant",
        "Category",
        "Status",
        "Subtotal",
        "Tax",
        "Tip",
        "Total",
    ]
    _write_header(receipts, receipt_headers)
    for index, receipt in enumerate(dataset.receipts, start=2):
        receipts.cell(row=index, column=1, value=receipt.id)
        date_cell = receipts.cell(row=index, column=2, value=receipt.receipt_date)
        date_cell.number_format = "yyyy-mm-dd"
        receipts.cell(row=index, column=3, value=receipt.merchant)
        receipts.cell(row=index, column=4, value=category_label(receipt.category))
        receipts.cell(row=index, column=5, value=receipt.status)
        _money_cell(receipts, index, 6, receipt.subtotal_cents)
        _money_cell(receipts, index, 7, receipt.tax_cents)
        _money_cell(receipts, index, 8, receipt.tip_cents)
        _money_cell(receipts, index, 9, receipt.total_cents)
    receipt_total_row = len(dataset.receipts) + 2
    receipts.cell(row=receipt_total_row, column=1, value="Total")
    for column in range(6, 10):
        letter = get_column_letter(column)
        receipts.cell(
            row=receipt_total_row,
            column=column,
            value=(
                f"=SUM({letter}2:{letter}{receipt_total_row - 1})"
                if dataset.receipts
                else 0
            ),
        )
        receipts.cell(row=receipt_total_row, column=column).number_format = "#,##0.00"
        receipts.cell(row=receipt_total_row, column=column).font = Font(bold=True)
    receipts.auto_filter.ref = f"A1:I{max(1, receipt_total_row - 1)}"
    _autosize(receipts)

    items = workbook.create_sheet("Items")
    _write_header(
        items,
        ["Receipt ID", "Date", "Merchant", "Item", "Quantity", "Unit price", "Line total"],
    )
    for index, item in enumerate(dataset.items, start=2):
        items.cell(row=index, column=1, value=item.receipt_id)
        date_cell = items.cell(row=index, column=2, value=item.receipt_date)
        date_cell.number_format = "yyyy-mm-dd"
        items.cell(row=index, column=3, value=item.merchant)
        items.cell(row=index, column=4, value=item.name)
        quantity = items.cell(row=index, column=5, value=Decimal(item.quantity_milli) / Decimal(1000))
        quantity.number_format = "0.###"
        _money_cell(items, index, 6, item.unit_price_cents)
        _money_cell(items, index, 7, item.total_cents)
    item_total_row = len(dataset.items) + 2
    items.cell(row=item_total_row, column=1, value="Total")
    items.cell(
        row=item_total_row,
        column=7,
        value=f"=SUM(G2:G{item_total_row - 1})" if dataset.items else 0,
    )
    items.cell(row=item_total_row, column=7).number_format = "#,##0.00"
    items.cell(row=item_total_row, column=7).font = Font(bold=True)
    items.auto_filter.ref = f"A1:G{max(1, item_total_row - 1)}"
    _autosize(items)

    splits = workbook.create_sheet("Splits")
    _write_header(
        splits,
        ["Receipt ID", "Merchant", "Participant", "Guest", "Subtotal", "Tax", "Tip", "Total"],
    )
    for index, allocation in enumerate(dataset.allocations, start=2):
        splits.cell(row=index, column=1, value=allocation.receipt_id)
        splits.cell(row=index, column=2, value=allocation.merchant)
        splits.cell(row=index, column=3, value=allocation.participant_name)
        splits.cell(row=index, column=4, value="yes" if allocation.is_guest else "no")
        _money_cell(splits, index, 5, allocation.subtotal_cents)
        _money_cell(splits, index, 6, allocation.tax_cents)
        _money_cell(splits, index, 7, allocation.tip_cents)
        _money_cell(splits, index, 8, allocation.total_cents)
    split_total_row = len(dataset.allocations) + 2
    splits.cell(row=split_total_row, column=1, value="Total")
    for column in range(5, 9):
        letter = get_column_letter(column)
        splits.cell(
            row=split_total_row,
            column=column,
            value=(
                f"=SUM({letter}2:{letter}{split_total_row - 1})"
                if dataset.allocations
                else 0
            ),
        )
        splits.cell(row=split_total_row, column=column).number_format = "#,##0.00"
        splits.cell(row=split_total_row, column=column).font = Font(bold=True)
    splits.auto_filter.ref = f"A1:H{max(1, split_total_row - 1)}"
    _autosize(splits)

    settlements = workbook.create_sheet("Settlements")
    _write_header(settlements, ["Date", "From", "To", "Amount", "Currency", "Status"])
    for index, settlement in enumerate(dataset.settlements, start=2):
        date_cell = settlements.cell(
            row=index,
            column=1,
            value=settlement.paid_at.date() if settlement.paid_at else settlement.created_at.date(),
        )
        date_cell.number_format = "yyyy-mm-dd"
        settlements.cell(row=index, column=2, value=settlement.from_display_name or settlement.from_user_id)
        settlements.cell(row=index, column=3, value=settlement.to_display_name or settlement.to_user_id)
        _money_cell(settlements, index, 4, settlement.amount_cents)
        settlements.cell(row=index, column=5, value=settlement.currency)
        settlements.cell(row=index, column=6, value=settlement.status)
    settlement_total_row = len(dataset.settlements) + 2
    settlements.cell(row=settlement_total_row, column=1, value="Total")
    settlements.cell(
        row=settlement_total_row,
        column=4,
        value=(
            f"=SUM(D2:D{settlement_total_row - 1})" if dataset.settlements else 0
        ),
    )
    settlements.cell(row=settlement_total_row, column=4).number_format = "#,##0.00"
    settlements.cell(row=settlement_total_row, column=4).font = Font(bold=True)
    _autosize(settlements)

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _csv_bytes(rows: Iterable[Iterable[object]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue().encode("utf-8")


def build_csv_zip(dataset: ExportDataset) -> bytes:
    """Build a ZIP with one CSV per workbook table."""

    summary_rows = [
        ["Category", "Amount", "Currency"],
        *[
            [category_label(item.category), format_amount(item.total_cents), dataset.currency]
            for item in dataset.category_totals
        ],
        ["Total", format_amount(dataset.total_cents), dataset.currency],
        ["Scanned receipts", dataset.receipt_count, ""],
        ["Ledger expenses", dataset.expense_count, ""],
    ]
    receipt_rows = [
        ["Receipt ID", "Date", "Merchant", "Category", "Status", "Subtotal", "Tax", "Tip", "Total"],
        *[
            [
                receipt.id,
                receipt.receipt_date.isoformat(),
                receipt.merchant,
                category_label(receipt.category),
                receipt.status,
                format_amount(receipt.subtotal_cents),
                format_amount(receipt.tax_cents),
                format_amount(receipt.tip_cents),
                format_amount(receipt.total_cents),
            ]
            for receipt in dataset.receipts
        ],
    ]
    item_rows = [
        ["Receipt ID", "Date", "Merchant", "Item", "Quantity", "Unit price", "Line total"],
        *[
            [
                item.receipt_id,
                item.receipt_date.isoformat(),
                item.merchant,
                item.name,
                format((Decimal(item.quantity_milli) / Decimal(1000)).normalize(), "f"),
                format_amount(item.unit_price_cents),
                format_amount(item.total_cents),
            ]
            for item in dataset.items
        ],
    ]
    split_rows = [
        ["Receipt ID", "Merchant", "Participant", "Guest", "Subtotal", "Tax", "Tip", "Total"],
        *[
            [
                allocation.receipt_id,
                allocation.merchant,
                allocation.participant_name,
                "yes" if allocation.is_guest else "no",
                format_amount(allocation.subtotal_cents),
                format_amount(allocation.tax_cents),
                format_amount(allocation.tip_cents),
                format_amount(allocation.total_cents),
            ]
            for allocation in dataset.allocations
        ],
    ]
    settlement_rows = [
        ["Date", "From", "To", "Amount", "Currency", "Status"],
        *[
            [
                (settlement.paid_at or settlement.created_at).date().isoformat(),
                settlement.from_display_name or settlement.from_user_id,
                settlement.to_display_name or settlement.to_user_id,
                format_amount(settlement.amount_cents),
                settlement.currency,
                settlement.status,
            ]
            for settlement in dataset.settlements
        ],
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("summary.csv", _csv_bytes(summary_rows))
        archive.writestr("receipts.csv", _csv_bytes(receipt_rows))
        archive.writestr("items.csv", _csv_bytes(item_rows))
        archive.writestr("splits.csv", _csv_bytes(split_rows))
        archive.writestr("settlements.csv", _csv_bytes(settlement_rows))
    return buffer.getvalue()


def build_report_card(
    summary: MonthlySummary,
    *,
    chat_title: str,
    budgets: Iterable[BudgetStatus] = (),
) -> str:
    """Build a Telegram-safe HTML monthly report card."""

    lines = [
        f"<b>{html.escape(chat_title)}</b>",
        f"<b>Report: {format_month(summary.month)}</b>",
        f"Currency: {summary.currency}",
        "",
        f"Total spend: <b>{format_cents(summary.total_cents, summary.currency)}</b>",
        f"Scanned receipts: {summary.receipt_count} · Ledger entries: {summary.expense_count}",
    ]
    if not summary.categories:
        lines.append("")
        lines.append("No expenses were recorded for this month.")
    else:
        lines.append("")
        lines.append("<b>Top categories</b>")
        for category in summary.categories[:6]:
            lines.append(
                f"• {html.escape(category_label(category.category))}: "
                f"{format_cents(category.total_cents, summary.currency)}"
            )
    budget_lines = [format_budget_line(status, summary.currency) for status in budgets]
    if budget_lines:
        lines.append("")
        lines.append("<b>Budgets</b>")
        lines.extend(f"• {html.escape(line)}" for line in budget_lines)
    return "\n".join(lines)


def _tag_name(tag: str) -> str:
    match = _TAG_NAME_RE.match(tag)
    return match.group(1).lower() if match else "b"


def split_html_chunks(text: str, limit: int = REPORT_CHUNK_LIMIT) -> list[str]:
    """Split HTML into chunks below Telegram's limit without breaking tags."""

    if limit < 200:
        raise ValueError("Chunk limit is too small")
    if not text:
        return [""]
    if len(text) <= limit:
        return [text]

    effective_limit = max(200, limit - 64)
    tokens = re.findall(r"<[^>]+>|[^<]+", text)
    chunks: list[str] = []
    current: list[str] = []
    current_length = 0
    stack: list[str] = []

    def closing() -> str:
        return "".join(f"</{_tag_name(tag)}>" for tag in reversed(stack))

    def flush() -> None:
        nonlocal current, current_length
        if current:
            chunks.append("".join(current) + closing())
            current = list(stack)
            current_length = sum(len(tag) for tag in stack)

    for token in tokens:
        if token.startswith("<"):
            if token.startswith("</"):
                if stack:
                    stack.pop()
            else:
                stack.append(token)
            current.append(token)
            current_length += len(token)
            continue
        for piece in re.split(r"(\s+)", token):
            if not piece:
                continue
            reserve = len(closing())
            if current_length + len(piece) + reserve > effective_limit and current:
                flush()
                reserve = len(closing())
            if len(piece) + reserve + current_length > effective_limit:
                available = max(1, effective_limit - current_length - reserve)
                for start in range(0, len(piece), available):
                    part = piece[start : start + available]
                    if current_length + len(part) + len(closing()) > effective_limit and current:
                        flush()
                    current.append(part)
                    current_length += len(part)
            else:
                current.append(piece)
                current_length += len(piece)
    if current:
        chunks.append("".join(current) + closing())
    return [chunk for chunk in chunks if chunk]


def export_filename(month: str, kind: str) -> str:
    if kind not in {"xlsx", "csv"}:
        raise ValueError("Unsupported export kind")
    extension = "zip" if kind == "csv" else kind
    return f"expenses-{parse_month(month)}.{extension}"