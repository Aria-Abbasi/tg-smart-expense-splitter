"""Exact-cent split allocation tests."""

from __future__ import annotations

import pytest

from finance.split import (
    SplitError,
    SplitItem,
    SplitParticipant,
    allocate_proportionally,
    compute_split,
)


def test_largest_remainder_sums_exactly_and_is_deterministic() -> None:
    assert allocate_proportionally(100, [1, 1, 1]) == [34, 33, 33]
    assert allocate_proportionally(100, [2, 1]) == [67, 33]
    assert allocate_proportionally(3098, [2475, 1200]) == [2086, 1012]
    assert sum(allocate_proportionally(999, [7, 11, 13, 17])) == 999
    assert allocate_proportionally(0, [5, 5]) == [0, 0]
    assert allocate_proportionally(10, [0, 0]) == [5, 5]
    assert allocate_proportionally(10, []) == []


def test_proportional_tax_and_tip_sum_to_receipt_total() -> None:
    items = [
        SplitItem(item_id=1, name="Latte", total_cents=900),
        SplitItem(item_id=2, name="Croissant", total_cents=425),
        SplitItem(item_id=3, name="Avocado Toast", total_cents=1150),
    ]
    participants = [
        SplitParticipant(1, "Aria"),
        SplitParticipant(2, "Sam"),
        SplitParticipant(3, "Riley"),
    ]
    result = compute_split(
        items=items,
        participants=participants,
        shares_by_item={1: {1, 2}, 2: {2}, 3: {1, 2, 3}},
        tax_cents=223,
        tip_cents=400,
        total_cents=3098,
    )
    assert sum(item.subtotal_cents for item in result.allocations) == 2475
    assert sum(item.tax_cents for item in result.allocations) == 223
    assert sum(item.tip_cents for item in result.allocations) == 400
    assert sum(item.total_cents for item in result.allocations) == 3098
    assert all(
        item.total_cents == item.subtotal_cents + item.tax_cents + item.tip_cents
        for item in result.allocations
    )
    aria = next(item for item in result.allocations if item.display_name == "Aria")
    assert aria.subtotal_cents == 834
    assert result.mode == "items"


def test_equal_split_mode() -> None:
    result = compute_split(
        items=[SplitItem(1, "Shared", 2475)],
        participants=[SplitParticipant(1, "A"), SplitParticipant(2, "B"), SplitParticipant(3, "C")],
        shares_by_item={},
        tax_cents=223,
        tip_cents=400,
        total_cents=3098,
        mode="equal",
    )
    assert [allocation.total_cents for allocation in result.allocations] == [1034, 1032, 1032]
    assert sum(allocation.total_cents for allocation in result.allocations) == 3098


def test_unassigned_items_are_rejected() -> None:
    with pytest.raises(SplitError) as error:
        compute_split(
            items=[SplitItem(1, "One", 500), SplitItem(2, "Two", 500)],
            participants=[SplitParticipant(1, "A")],
            shares_by_item={1: {1}},
            tax_cents=0,
            tip_cents=0,
            total_cents=1000,
        )
    assert error.value.unassigned_item_ids == (2,)


def test_unknown_participant_is_rejected() -> None:
    with pytest.raises(SplitError):
        compute_split(
            items=[SplitItem(1, "One", 500)],
            participants=[SplitParticipant(1, "A")],
            shares_by_item={1: {99}},
            tax_cents=0,
            tip_cents=0,
            total_cents=500,
        )


def test_totals_must_reconcile() -> None:
    with pytest.raises(SplitError):
        compute_split(
            items=[SplitItem(1, "One", 500)],
            participants=[SplitParticipant(1, "A")],
            shares_by_item={1: {1}},
            tax_cents=0,
            tip_cents=0,
            total_cents=600,
        )


def test_invalid_mode_and_empty_participants() -> None:
    with pytest.raises(SplitError):
        compute_split(
            items=[SplitItem(1, "One", 500)],
            participants=[SplitParticipant(1, "A")],
            shares_by_item={1: {1}},
            tax_cents=0,
            tip_cents=0,
            total_cents=500,
            mode="weighted",
        )
    with pytest.raises(SplitError):
        compute_split(
            items=[SplitItem(1, "One", 500)],
            participants=[],
            shares_by_item={1: {1}},
            tax_cents=0,
            tip_cents=0,
            total_cents=500,
        )
