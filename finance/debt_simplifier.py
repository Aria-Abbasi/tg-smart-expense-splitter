"""Minimum-cash-flow debt simplification.

Balances are integer cents and must sum to zero. For small groups the planner
computes a maximum-cardinality partition of zero-sum participants and settles
each irreducible group with exactly (group size - 1) transfers. That count is
provably minimal: any valid settlement of a group of k participants needs at
least k-1 transfers. Groups larger than the configured exact limit use the
deterministic greedy largest-debtor/largest-creditor algorithm.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from dataclasses import dataclass


class BalanceError(ValueError):
    """Raised when a balance vector cannot represent a closed ledger."""


@dataclass(frozen=True, slots=True)
class Transfer:
    from_user_id: int
    to_user_id: int
    amount_cents: int


@dataclass(frozen=True, slots=True)
class SimplificationResult:
    transfers: tuple[Transfer, ...]
    original_balance_count: int
    simplified_count: int
    exact: bool


def _greedy(entries: list[tuple[int, int]]) -> list[Transfer]:
    debtors = sorted([(-amount, uid) for uid, amount in entries if amount < 0])
    creditors = sorted([(amount, uid) for uid, amount in entries if amount > 0], reverse=True)
    debtors = sorted(debtors, key=lambda pair: (-pair[0], pair[1]))
    creditors = sorted(creditors, key=lambda pair: (-pair[0], pair[1]))
    debtor_index = 0
    creditor_index = 0
    transfers: list[Transfer] = []
    while debtor_index < len(debtors) and creditor_index < len(creditors):
        debt, debtor_id = debtors[debtor_index]
        credit, creditor_id = creditors[creditor_index]
        amount = min(debt, credit)
        if amount > 0 and debtor_id != creditor_id:
            transfers.append(
                Transfer(from_user_id=debtor_id, to_user_id=creditor_id, amount_cents=amount)
            )
        debtors[debtor_index] = (debt - amount, debtor_id)
        creditors[creditor_index] = (credit - amount, creditor_id)
        if debtors[debtor_index][0] == 0:
            debtor_index += 1
        if creditors[creditor_index][0] == 0:
            creditor_index += 1
    return transfers


def _exact_groups(entries: list[tuple[int, int]]) -> list[list[tuple[int, int]]]:
    ordered = sorted(entries, key=lambda pair: pair[0])
    values = [amount for _, amount in ordered]
    size = len(ordered)
    mask_total = 1 << size
    sums = [0] * mask_total
    for mask in range(1, mask_total):
        low = mask & -mask
        index = low.bit_length() - 1
        sums[mask] = sums[mask ^ low] + values[index]

    @functools.cache
    def solve(mask: int) -> tuple[int, tuple[int, ...]]:
        if mask == 0:
            return 0, ()
        first = mask & -mask
        best_count = -1
        best_groups: tuple[int, ...] = ()
        subset = mask
        while subset:
            if subset & first and sums[subset] == 0:
                count, groups = solve(mask ^ subset)
                candidate = count + 1
                if candidate > best_count:
                    best_count = candidate
                    best_groups = (subset, *groups)
            subset = (subset - 1) & mask
        return best_count, best_groups

    count, groups = solve(mask_total - 1)
    if count <= 0:
        return []
    return [
        [ordered[index] for index in range(size) if group & (1 << index)]
        for group in groups
    ]


def simplify_debts(
    balances: Mapping[int, int],
    *,
    max_exact_participants: int = 12,
) -> SimplificationResult:
    """Return transfers that settle every balance with minimal cash flow."""

    normalized: dict[int, int] = {}
    for user_id, amount in balances.items():
        if not isinstance(user_id, int) or not isinstance(amount, int):
            raise BalanceError("Balance keys and values must be integers")
        if amount:
            normalized[user_id] = amount
    if sum(normalized.values()) != 0:
        raise BalanceError("Balances must sum to zero before simplification")
    if not normalized:
        return SimplificationResult(
            transfers=(),
            original_balance_count=0,
            simplified_count=0,
            exact=True,
        )
    if len(normalized) == 1:
        raise BalanceError("A single non-zero balance cannot sum to zero")

    entries = sorted(normalized.items())
    exact = len(entries) <= max_exact_participants
    if exact:
        groups = _exact_groups(entries)
        transfers: list[Transfer] = []
        for group in groups:
            transfers.extend(_greedy(group))
    else:
        transfers = _greedy(entries)

    transfers.sort(key=lambda transfer: (transfer.from_user_id, transfer.to_user_id, transfer.amount_cents))
    if any(
        transfer.amount_cents <= 0 or transfer.from_user_id == transfer.to_user_id
        for transfer in transfers
    ):
        raise BalanceError("Simplification produced an invalid transfer")

    remaining = dict(normalized)
    for transfer in transfers:
        remaining[transfer.from_user_id] += transfer.amount_cents
        remaining[transfer.to_user_id] -= transfer.amount_cents
    if any(remaining.values()):
        raise BalanceError("Simplification did not settle the ledger exactly")
    return SimplificationResult(
        transfers=tuple(transfers),
        original_balance_count=len(normalized),
        simplified_count=len(transfers),
        exact=exact,
    )
