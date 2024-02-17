"""HTML card rendering for Telegram messages."""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal

from db.models import (
    AllocationRecord,
    BalanceRow,
    ItemRecord,
    MemberRecord,
    ParticipantRecord,
    ReceiptRecord,
    SettlementRecord,
)
from finance.budgets import BudgetStatus, format_budget_line
from finance.categories import CATEGORIES, category_label
from finance.money import format_cents

MAX_ITEM_LINES = 18


def escape(value: object) -> str:
    return html.escape(str(value), quote=False)


def format_quantity(quantity_milli: int) -> str:
    if quantity_milli % 1000 == 0:
        return str(quantity_milli // 1000)
    return format(Decimal(quantity_milli) / Decimal(1000), "f").rstrip("0").rstrip(".")


def format_date(value: date) -> str:
    return value.strftime("%d %b %Y")


def format_datetime(value: datetime) -> str:
    return value.strftime("%d %b %Y %H:%M UTC")


def _issue_lines(receipt: ReceiptRecord) -> list[str]:
    lines = []
    for issue in receipt.parse_issues:
        marker = "Error" if issue.severity == "error" else ("Note" if issue.severity == "info" else "Warning")
        lines.append(f"• {marker}: {escape(issue.message)}")
    return lines


def receipt_card(receipt: ReceiptRecord, items: Sequence[ItemRecord]) -> str:
    lines = [
        f"<b>Receipt #{receipt.id}</b>",
        f"Merchant: {escape(receipt.merchant)}",
        f"Date: {format_date(receipt.receipt_date)}",
        f"Currency: {escape(receipt.currency)}",
        f"Category: {escape(category_label(receipt.category))}",
        "",
        "<b>Line items</b>",
    ]
    for index, item in enumerate(items[:MAX_ITEM_LINES], start=1):
        lines.append(
            f"{index}. {escape(format_quantity(item.quantity_milli))} × {escape(item.name)} — "
            f"{format_cents(item.total_cents, receipt.currency)}"
        )
    if len(items) > MAX_ITEM_LINES:
        lines.append(f"…and {len(items) - MAX_ITEM_LINES} more items")
    lines.extend(
        [
            "",
            f"Subtotal: {format_cents(receipt.subtotal_cents, receipt.currency)}",
            f"Tax: {format_cents(receipt.tax_cents, receipt.currency)}",
            f"Tip: {format_cents(receipt.tip_cents, receipt.currency)}",
            f"<b>Total: {format_cents(receipt.total_cents, receipt.currency)}</b>",
        ]
    )
    issue_lines = _issue_lines(receipt)
    if issue_lines:
        lines.extend(["", "<b>Please review</b>", *issue_lines])
    if not receipt.has_errors:
        lines.extend(["", "Choose who shared each item, or use an equal split."])
    else:
        lines.extend(["", "Fix the totals before choosing sharers."])
    return "\n".join(lines)


def wizard_page(
    *,
    receipt: ReceiptRecord,
    items: Sequence[ItemRecord],
    page: int,
    page_count: int,
    share_counts: dict[int, int],
    selected_item_ids: set[int],
    target_participant_id: int,
    target_name: str | None,
    unassigned_count: int,
    is_host: bool,
) -> str:
    if target_participant_id:
        header = f"<b>Assigning for {escape(target_name or 'guest')}</b>"
    else:
        header = "<b>Choose your items</b>"
    mode_label = (
        "Equal split across all participants"
        if receipt.split_mode == "equal"
        else "Item split with prorated tax and tip"
    )
    lines = [
        header,
        f"Receipt #{receipt.id} · {escape(receipt.merchant)} · "
        f"<b>{format_cents(receipt.total_cents, receipt.currency)}</b>",
        f"Mode: {escape(mode_label)}",
        f"Page {page + 1} of {page_count}",
        "",
    ]
    for item in items:
        marker = "[x]" if item.id in selected_item_ids else "[ ]"
        count = share_counts.get(item.id, 0)
        lines.append(
            f"{marker} {escape(format_quantity(item.quantity_milli))}× {escape(item.name)} — "
            f"{format_cents(item.total_cents, receipt.currency)} · {count} "
            f"{'sharer' if count == 1 else 'sharers'}"
        )
    lines.append("")
    if receipt.split_mode == "items" and unassigned_count:
        lines.append(f"{unassigned_count} item(s) still need at least one sharer.")
    elif receipt.split_mode == "items":
        lines.append("Every item has at least one sharer.")
    else:
        lines.append("Equal split ignores item selections; each participant gets an equal share.")
    if target_participant_id:
        lines.append("Host controls are active for this guest participant.")
    elif not is_host:
        lines.append("The person who added the receipt confirms the final split.")
    return "\n".join(lines)


def members_view(
    *,
    receipt: ReceiptRecord,
    participants: Sequence[ParticipantRecord],
    item_counts: dict[int, int],
    page: int,
    actor_user_id: int,
    is_host: bool,
) -> str:
    lines = [
        f"<b>Participants · receipt #{receipt.id}</b>",
        f"{escape(receipt.merchant)} · {format_cents(receipt.total_cents, receipt.currency)}",
        "",
    ]
    for participant in participants:
        identity = "you" if participant.user_id == actor_user_id else (
            "guest" if participant.is_guest else "member"
        )
        lines.append(
            f"• {escape(participant.display_name)} — {item_counts.get(participant.id, 0)} item(s) "
            f"({identity})"
        )
    lines.extend(
        [
            "",
            "Each member claims their own items. Hosts can assign items for guests only.",
        ]
    )
    if not is_host:
        lines.append("Only the host can add guests or change the split mode.")
    return "\n".join(lines)


def summary_card(
    receipt: ReceiptRecord,
    allocations: Sequence[AllocationRecord],
    items_by_participant: Mapping[int, Sequence[str]] | None = None,
) -> str:
    lines = [
        f"<b>Split summary · receipt #{receipt.id}</b>",
        f"{escape(receipt.merchant)} · {format_date(receipt.receipt_date)}",
        f"Mode: {'equal' if receipt.split_mode == 'equal' else 'items'}",
        "",
    ]
    for allocation in allocations:
        guest = " (guest)" if allocation.is_guest else ""
        lines.append(
            f"<b>{escape(allocation.display_name)}</b>{guest}: "
            f"{format_cents(allocation.total_cents, receipt.currency)} "
            f"= items {format_cents(allocation.subtotal_cents, receipt.currency)} + "
            f"tax {format_cents(allocation.tax_cents, receipt.currency)} + "
            f"tip {format_cents(allocation.tip_cents, receipt.currency)}"
        )
        labels = items_by_participant.get(allocation.participant_id, ()) if items_by_participant else ()
        if labels:
            shown = ", ".join(escape(label) for label in labels[:6])
            suffix = f", and {len(labels) - 6} more" if len(labels) > 6 else ""
            lines.append(f"   Items: {shown}{suffix}")
    lines.extend(
        [
            "",
            f"Receipt total: <b>{format_cents(receipt.total_cents, receipt.currency)}</b>",
            "All allocations sum exactly to the receipt total.",
            "Guest shares are covered by the host in group balances.",
            "",
            "Confirm to record this receipt as a group expense.",
        ]
    )
    return "\n".join(lines)


def final_card(receipt: ReceiptRecord, allocations: Sequence[AllocationRecord], expense_id: int) -> str:
    lines = [
        f"<b>Split confirmed · receipt #{receipt.id}</b>",
        f"{escape(receipt.merchant)} · {format_date(receipt.receipt_date)}",
        f"Recorded as expense #{expense_id} in {escape(receipt.currency)}.",
        "",
    ]
    for allocation in allocations:
        guest = " (guest)" if allocation.is_guest else ""
        lines.append(
            f"• {escape(allocation.display_name)}{guest}: "
            f"{format_cents(allocation.total_cents, receipt.currency)}"
        )
    lines.extend(
        [
            "",
            f"Total: <b>{format_cents(receipt.total_cents, receipt.currency)}</b>",
            "Use /balance to see net positions and /settle for the shortest set of transfers.",
        ]
    )
    return "\n".join(lines)


def cancelled_card(receipt: ReceiptRecord) -> str:
    return (
        f"<b>Receipt #{receipt.id} cancelled</b>\n"
        f"{escape(receipt.merchant)}\n"
        "No expense was added to the group ledger."
    )


def balance_card(chat_title: str, currency: str, rows: Sequence[BalanceRow]) -> str:
    lines = [f"<b>Balances · {escape(chat_title)}</b>", f"Currency: {escape(currency)}", ""]
    if not rows:
        lines.append("All settled up.")
        return "\n".join(lines)
    for row in rows:
        if row.net_cents > 0:
            status = "is owed"
        elif row.net_cents < 0:
            status = "owes"
        else:
            status = "settled"
        lines.append(
            f"• {escape(row.display_name)}: "
            f"{format_cents(row.net_cents, currency, signed=True)} ({status})"
        )
    lines.extend(["", "Net positions always sum to zero."])
    return "\n".join(lines)


def settle_card(
    chat_title: str,
    currency: str,
    settlements: Sequence[SettlementRecord],
    *,
    exact: bool = True,
    original_count: int = 0,
    simplified_count: int = 0,
) -> str:
    lines = [
        f"<b>Suggested settlements · {escape(chat_title)}</b>",
        f"Currency: {escape(currency)}",
        "",
    ]
    if not settlements:
        lines.append("No transfers are needed. Everyone is settled up.")
        return "\n".join(lines)
    for settlement in settlements:
        lines.append(
            f"• {escape(settlement.from_display_name or str(settlement.from_user_id))} pays "
            f"{escape(settlement.to_display_name or str(settlement.to_user_id))} "
            f"<b>{format_cents(settlement.amount_cents, currency)}</b>"
        )
    lines.append("")
    if original_count:
        lines.append(
            f"Plan: {original_count} balance(s) reduced to {simplified_count} transfer(s)."
        )
    if exact:
        lines.append("This plan has the minimum possible transfer count for the current balances.")
    else:
        lines.append(
            "This group exceeds the exact planner limit, so the deterministic greedy plan is used."
        )
    lines.append("The debtor or creditor can mark a transfer paid below.")
    return "\n".join(lines)


def history_card(
    chat_title: str, receipts: Sequence[ReceiptRecord], *, page: int, page_count: int, total: int
) -> str:
    lines = [
        f"<b>Receipt history · {escape(chat_title)}</b>",
        f"Page {page + 1} of {page_count} · {total} receipt(s)",
        "",
    ]
    if not receipts:
        lines.append("No receipts have been created yet. Use /newreceipt to add one.")
        return "\n".join(lines)
    for receipt in receipts:
        lines.append(
            f"<b>#{receipt.id}</b> {escape(receipt.merchant)} · "
            f"{format_date(receipt.receipt_date)} · "
            f"{format_cents(receipt.total_cents, receipt.currency)} · "
            f"{escape(receipt.status)} · {escape(category_label(receipt.category))}"
        )
    lines.extend(["", "Use /split <id> to open a draft receipt."])
    return "\n".join(lines)


def whoami_card(actor_name: str, user_id: int, username: str | None, member: MemberRecord | None) -> str:
    lines = [
        "<b>Your identity</b>",
        f"Name: {escape(actor_name)}",
        f"Telegram user ID: <code>{user_id}</code>",
        f"Username: {escape('@' + username) if username else 'not set'}",
    ]
    if member is not None:
        lines.extend(
            [
                f"Chat ID: <code>{member.chat_id}</code>",
                f"Member since: {format_datetime(member.joined_at)}",
            ]
        )
    return "\n".join(lines)


def budget_list_card(
    chat_title: str, currency: str, statuses: Sequence[BudgetStatus]
) -> str:
    lines = [f"<b>Budgets · {escape(chat_title)}</b>", f"Currency: {escape(currency)}", ""]
    if not statuses:
        lines.append("No budgets yet. Set one with /budget <category> <monthly amount>.")
        return "\n".join(lines)
    for status in statuses:
        lines.append(f"• {escape(format_budget_line(status, currency))}")
    return "\n".join(lines)


def budget_saved_card(status: BudgetStatus, currency: str) -> str:
    level = {
        "ok": "Under budget",
        "warning": "Above 80 percent",
        "exceeded": "Budget exceeded",
    }[status.level]
    return (
        f"<b>Budget saved</b>\n"
        f"{escape(format_budget_line(status, currency))}\n"
        f"Status: {level}"
    )


def start_text(chat_title: str) -> str:
    return (
        f"<b>Smart Expense Splitter</b>\n"
        f"Active chat: {escape(chat_title)}\n\n"
        "Scan a receipt, choose who shared each item, and let the bot prorate tax and tip "
        "to the cent. Group balances are reduced to the fewest settlement transfers.\n\n"
        "<b>Get started</b>\n"
        "/newreceipt — send a receipt photo or typed receipt lines\n"
        "/split &lt;id&gt; — open the split wizard for a receipt\n"
        "/balance — net positions for this chat\n"
        "/settle — shortest transfer plan\n"
        "/paid &lt;amount&gt; [note] — record a group expense you paid\n"
        "/budget &lt;category&gt; &lt;amount&gt; — set a monthly cap\n"
        "/report [YYYY-MM] — monthly summary\n"
        "/export xlsx|csv [YYYY-MM] — download a workbook\n"
        "/history — recent receipts\n"
        "/cancel — abandon the current action"
    )


def help_text() -> str:
    return (
        "<b>Commands</b>\n"
        "/start — introduction and quick actions\n"
        "/help — this command list\n"
        "/newreceipt — start a receipt photo or text capture\n"
        "/split &lt;id&gt; — open or review a receipt split\n"
        "/cancel — abandon the current action and cancel a draft\n"
        "/whoami — show your Telegram and chat identifiers\n"
        "/paid &lt;amount&gt; [note] — record an equal group expense you paid\n"
        "/balance — current net balances\n"
        "/settle — minimum-transfer settlement plan\n"
        "/history — paginated receipt history\n"
        "/budget &lt;category&gt; &lt;amount|off&gt; — manage monthly budgets\n"
        "/report [YYYY-MM] — category report card\n"
        "/export xlsx|csv [YYYY-MM] — downloadable XLSX or CSV ZIP\n\n"
        "Receipt text fallback format: one item per line with an optional quantity, "
        "then Subtotal, Tax, Tip, and Total lines.\n"
        "<code>2 x Latte 9.00</code>\n"
        "<code>Subtotal 9.00</code>"
    )



def categories_text() -> str:
    return "Categories: " + ", ".join(category_label(category) for category in CATEGORIES)
