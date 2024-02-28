"""Minimum-cash-flow debt simplification tests."""

from __future__ import annotations

import pytest

from finance.debt_simplifier import BalanceError, Transfer, simplify_debts


def _settled(balances: dict[int, int], transfers: tuple[Transfer, ...]) -> dict[int, int]:
    result = dict(balances)
    for transfer in transfers:
        result[transfer.from_user_id] += transfer.amount_cents
        result[transfer.to_user_id] -= transfer.amount_cents
    return result


def test_five_participant_plan_is_exact_and_zero_sum() -> None:
    balances = {1: -1200, 2: -900, 3: 500, 4: 600, 5: 1000}
    result = simplify_debts(balances)
    assert result.original_balance_count == 5
    assert result.exact is True
    assert result.simplified_count == len(result.transfers)
    assert result.simplified_count == 4
    assert _settled(balances, result.transfers) == {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
    assert all(transfer.amount_cents > 0 for transfer in result.transfers)
    assert all(transfer.from_user_id != transfer.to_user_id for transfer in result.transfers)
    assert list(result.transfers) == sorted(
        result.transfers,
        key=lambda transfer: (transfer.from_user_id, transfer.to_user_id, transfer.amount_cents),
    )


def test_exact_partition_beats_greedy() -> None:
    balances = {1: -1600, 2: -500, 3: -1500, 4: 1500, 5: 700, 6: 1400}
    exact = simplify_debts(balances)
    greedy = simplify_debts(balances, max_exact_participants=0)
    assert exact.exact is True
    assert greedy.exact is False
    assert exact.simplified_count == 4
    assert greedy.simplified_count == 5
    assert exact.simplified_count < greedy.simplified_count
    assert _settled(balances, exact.transfers) == {key: 0 for key in balances}
    assert _settled(balances, greedy.transfers) == {key: 0 for key in balances}


def test_empty_and_invalid_balances() -> None:
    empty = simplify_debts({})
    assert empty.transfers == ()
    assert empty.simplified_count == 0
    with pytest.raises(BalanceError):
        simplify_debts({1: 10, 2: -5})
    assert simplify_debts({1: 0, 2: 0}).transfers == ()


def test_large_group_uses_greedy_but_stays_valid() -> None:
    balances = {
        1: -600,
        2: -500,
        3: -400,
        4: -300,
        5: -200,
        6: -100,
        7: 100,
        8: 100,
        9: 200,
        10: 300,
        11: 400,
        12: 500,
        13: 500,
    }
    result = simplify_debts(balances)
    assert result.exact is False
    assert result.simplified_count <= 12
    assert _settled(balances, result.transfers) == {key: 0 for key in balances}
