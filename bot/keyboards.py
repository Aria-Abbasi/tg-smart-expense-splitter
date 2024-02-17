"""Compact inline keyboards and validated callback data factories."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from db.models import (
    ItemRecord,
    ParticipantRecord,
    ReceiptRecord,
    SettlementRecord,
)
from finance.categories import CATEGORIES, category_label
from finance.money import format_cents

PAGE_SIZE = 8


class ReceiptCB(CallbackData, prefix="rc"):
    action: str
    receipt_id: int
    value: str = ""


class WizardCB(CallbackData, prefix="wz"):
    action: str
    receipt_id: int
    page: int = 0
    item_id: int = 0
    participant_id: int = 0
    selected: int = 0
    value: str = ""


class HistoryCB(CallbackData, prefix="hi"):
    action: str = "page"
    page: int = 0


class SettlementCB(CallbackData, prefix="st"):
    action: str
    settlement_id: int


def _button(text: str, data: str) -> InlineKeyboardButton:
    label = " ".join(text.split())
    if len(label) > 58:
        label = label[:55].rstrip() + "..."
    return InlineKeyboardButton(text=label, callback_data=data)


def _markup(rows: Iterable[Sequence[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[list(row) for row in rows if row]
    )


def _quantity(quantity_milli: int) -> str:
    if quantity_milli % 1000 == 0:
        return str(quantity_milli // 1000)
    value = quantity_milli / 1000
    return f"{value:.3f}".rstrip("0").rstrip(".")


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return _markup(
        [
            [_button("New receipt", ReceiptCB(action="new", receipt_id=0).pack())],
            [
                _button("History", HistoryCB(action="page", page=0).pack()),
            ],
        ]
    )


def receipt_keyboard(
    receipt: ReceiptRecord,
    *,
    has_errors: bool,
    item_total_cents: int,
    is_host: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if not has_errors:
        rows.append(
            [_button("Choose sharers", ReceiptCB(action="confirm", receipt_id=receipt.id).pack())]
        )
    elif is_host:
        rows.append(
            [_button("Use item totals", ReceiptCB(action="recalc", receipt_id=receipt.id).pack())]
        )
    if is_host:
        rows.append(
            [
                _button("Edit totals", ReceiptCB(action="edit", receipt_id=receipt.id).pack()),
                _button("Category", ReceiptCB(action="cat", receipt_id=receipt.id).pack()),
            ]
        )
        rows.append(
            [_button("Cancel receipt", ReceiptCB(action="cancel", receipt_id=receipt.id).pack())]
        )
    if item_total_cents and not has_errors:
        rows.append(
            [_button("Refresh card", ReceiptCB(action="open", receipt_id=receipt.id).pack())]
        )
    return _markup(rows)


def category_keyboard(receipt_id: int) -> InlineKeyboardMarkup:
    rows = []
    row: list[InlineKeyboardButton] = []
    for category in CATEGORIES:
        row.append(
            _button(
                category_label(category),
                ReceiptCB(action="setcat", receipt_id=receipt_id, value=category).pack(),
            )
        )
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([_button("Back to receipt", ReceiptCB(action="open", receipt_id=receipt_id).pack())])
    return _markup(rows)


def wizard_keyboard(
    *,
    receipt: ReceiptRecord,
    page: int,
    page_count: int,
    items: Sequence[ItemRecord],
    selected_item_ids: set[int],
    share_counts: dict[int, int],
    target_participant_id: int,
    is_host: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in items:
        selected = item.id in selected_item_ids
        marker = "[x]" if selected else "[ ]"
        label = (
            f"{marker} {_quantity(item.quantity_milli)}x {item.name} "
            f"{format_cents(item.total_cents, receipt.currency)} "
            f"({share_counts.get(item.id, 0)})"
        )
        rows.append(
            [
                _button(
                    label,
                    WizardCB(
                        action="set",
                        receipt_id=receipt.id,
                        page=page,
                        item_id=item.id,
                        participant_id=target_participant_id,
                        selected=0 if selected else 1,
                    ).pack(),
                )
            ]
        )

    navigation = []
    if page > 0:
        navigation.append(
            _button(
                "Prev",
                WizardCB(
                    action="page",
                    receipt_id=receipt.id,
                    page=page - 1,
                    participant_id=target_participant_id,
                ).pack(),
            )
        )
    if page + 1 < page_count:
        navigation.append(
            _button(
                "Next",
                WizardCB(
                    action="page",
                    receipt_id=receipt.id,
                    page=page + 1,
                    participant_id=target_participant_id,
                ).pack(),
            )
        )
    if navigation:
        rows.append(navigation)

    rows.append(
        [
            _button(
                "Select all",
                WizardCB(
                    action="all",
                    receipt_id=receipt.id,
                    page=page,
                    participant_id=target_participant_id,
                    selected=1,
                ).pack(),
            ),
            _button(
                "Clear",
                WizardCB(
                    action="none",
                    receipt_id=receipt.id,
                    page=page,
                    participant_id=target_participant_id,
                    selected=0,
                ).pack(),
            ),
        ]
    )
    if target_participant_id == 0:
        rows.append(
            [
                _button(
                    "Assign page to me",
                    WizardCB(action="me", receipt_id=receipt.id, page=page).pack(),
                )
            ]
        )
        rows.append(
            [
                _button(
                    "Members",
                    WizardCB(
                        action="members",
                        receipt_id=receipt.id,
                        page=page,
                        participant_id=target_participant_id,
                    ).pack(),
                )
            ]
        )
        if is_host:
            rows.append(
                [
                    _button(
                        "Mode: equal" if receipt.split_mode == "items" else "Mode: items",
                        WizardCB(
                            action="mode",
                            receipt_id=receipt.id,
                            page=page,
                            value="equal" if receipt.split_mode == "items" else "items",
                        ).pack(),
                    )
                ]
            )
            rows.append(
                [
                    _button(
                        "Finish split",
                        WizardCB(action="done", receipt_id=receipt.id, page=page).pack(),
                    )
                ]
            )
    else:
        rows.append(
            [
                _button(
                    "Back to members",
                    WizardCB(action="members", receipt_id=receipt.id, page=page).pack(),
                )
            ]
        )
    footer = [
        _button("Receipt card", ReceiptCB(action="open", receipt_id=receipt.id).pack())
    ]
    if is_host:
        footer.append(
            _button("Cancel", ReceiptCB(action="cancel", receipt_id=receipt.id).pack())
        )
    rows.append(footer)
    return _markup(rows)


def members_keyboard(
    *,
    receipt: ReceiptRecord,
    participants: Sequence[ParticipantRecord],
    page: int,
    is_host: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if is_host:
        for participant in participants:
            if participant.is_guest:
                rows.append(
                    [
                        _button(
                            f"Assign items for {participant.display_name}",
                            WizardCB(
                                action="pm",
                                receipt_id=receipt.id,
                                participant_id=participant.id,
                                page=0,
                            ).pack(),
                        )
                    ]
                )
        rows.append(
            [
                _button(
                    "Add guest",
                    WizardCB(action="guestadd", receipt_id=receipt.id, page=page).pack(),
                )
            ]
        )
    rows.append(
        [
            _button(
                "Back to items",
                WizardCB(
                    action="page",
                    receipt_id=receipt.id,
                    page=page,
                ).pack(),
            )
        ]
    )
    return _markup(rows)


def summary_keyboard(receipt_id: int, page: int = 0, *, is_host: bool = True) -> InlineKeyboardMarkup:
    if not is_host:
        return _markup(
            [
                [
                    _button(
                        "Receipt card",
                        ReceiptCB(action="open", receipt_id=receipt_id).pack(),
                    )
                ]
            ]
        )
    return _markup(
        [
            [
                _button(
                    "Confirm split",
                    WizardCB(action="confirm", receipt_id=receipt_id).pack(),
                )
            ],
            [
                _button(
                    "Edit assignments",
                    WizardCB(action="edit", receipt_id=receipt_id, page=page).pack(),
                ),
                _button(
                    "Cancel",
                    WizardCB(action="cancel", receipt_id=receipt_id).pack(),
                ),
            ],
        ]
    )


def history_keyboard(page: int, page_count: int) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    if page > 0:
        rows.append([_button("Prev page", HistoryCB(action="page", page=page - 1).pack())])
    if page + 1 < page_count:
        rows.append([_button("Next page", HistoryCB(action="page", page=page + 1).pack())])
    if not rows:
        return None
    return _markup(rows)


def settle_keyboard(
    settlements: Sequence[SettlementRecord], actor_user_id: int | None = None
) -> InlineKeyboardMarkup | None:
    rows = []
    for settlement in settlements[:10]:
        if actor_user_id is not None and actor_user_id not in (
            settlement.from_user_id,
            settlement.to_user_id,
        ):
            continue
        amount = format_cents(settlement.amount_cents, settlement.currency)
        rows.append(
            [
                _button(
                    f"Mark paid: {settlement.from_display_name} to "
                    f"{settlement.to_display_name} {amount}",
                    SettlementCB(action="paid", settlement_id=settlement.id).pack(),
                )
            ]
        )
    return _markup(rows) if rows else None



def report_keyboard(month: str) -> InlineKeyboardMarkup:
    return _markup(
        [
            [
                _button(
                    "Download XLSX",
                    ReceiptCB(action="export", receipt_id=0, value=f"xlsx|{month}").pack(),
                ),
                _button(
                    "Download CSV ZIP",
                    ReceiptCB(action="export", receipt_id=0, value=f"csv|{month}").pack(),
                ),
            ]
        ]
    )
