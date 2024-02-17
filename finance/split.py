"""Exact-cent splitting with largest-remainder rounding."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from finance.money import MoneyError


class SplitError(ValueError):
    """Raised when a receipt cannot be split safely."""

    def __init__(self, message: str, *, unassigned_item_ids: Sequence[int] = ()) -> None:
        super().__init__(message)
        self.unassigned_item_ids = tuple(unassigned_item_ids)


@dataclass(frozen=True, slots=True)
class SplitItem:
    item_id: int
    name: str
    total_cents: int


@dataclass(frozen=True, slots=True)
class SplitParticipant:
    participant_id: int
    display_name: str
    is_guest: bool = False


@dataclass(frozen=True, slots=True)
class Allocation:
    participant_id: int
    display_name: str
    is_guest: bool
    subtotal_cents: int
    tax_cents: int
    tip_cents: int
    total_cents: int


@dataclass(frozen=True, slots=True)
class SplitResult:
    allocations: tuple[Allocation, ...]
    item_total_cents: int
    tax_cents: int
    tip_cents: int
    total_cents: int
    mode: str


def allocate_proportionally(total_cents: int, weights: Sequence[int]) -> list[int]:
    """Allocate an integer amount proportionally with largest-remainder rounding.

    The returned list always sums exactly to total_cents. A zero or negative
    total produces zeros. When every weight is zero the amount is split equally,
    which is the documented fallback for receipts without assigned items.
    """

    if total_cents < 0:
        raise MoneyError("Cannot allocate a negative amount")
    if not weights:
        return []
    if any(weight < 0 for weight in weights):
        raise MoneyError("Allocation weights must be non-negative")
    normalized = list(weights)
    weight_sum = sum(normalized)
    if total_cents == 0:
        return [0] * len(normalized)
    if weight_sum <= 0:
        normalized = [1] * len(normalized)
        weight_sum = len(normalized)

    base = [total_cents * weight // weight_sum for weight in normalized]
    remainder = total_cents - sum(base)
    if remainder:
        ranked = sorted(
            range(len(normalized)),
            key=lambda index: (-(total_cents * normalized[index] % weight_sum), index),
        )
        for index in ranked[:remainder]:
            base[index] += 1
    return base


def _validate_amount(name: str, value: int) -> None:
    if not isinstance(value, int) or value < 0:
        raise SplitError(f"{name} must be a non-negative integer number of cents")


def _equal_split(total_cents: int, participant_ids: Sequence[int]) -> dict[int, int]:
    shares = allocate_proportionally(total_cents, [1] * len(participant_ids))
    return dict(zip(participant_ids, shares, strict=True))


def compute_split(
    *,
    items: Sequence[SplitItem],
    participants: Sequence[SplitParticipant],
    shares_by_item: Mapping[int, set[int]],
    tax_cents: int,
    tip_cents: int,
    total_cents: int,
    mode: str = "items",
) -> SplitResult:
    """Compute a complete per-participant allocation.

    Item mode splits each item equally among its sharers, then prorates tax and
    tip by each participant's item subtotal. Equal mode divides subtotal, tax,
    and tip equally. Every component and the grand total sum exactly.
    """

    if mode not in {"items", "equal"}:
        raise SplitError("Split mode must be 'items' or 'equal'")
    _validate_amount("tax", tax_cents)
    _validate_amount("tip", tip_cents)
    _validate_amount("total", total_cents)
    if not items:
        raise SplitError("A receipt must contain at least one item")
    if not participants:
        raise SplitError("A receipt must contain at least one participant")

    participant_ids = [participant.participant_id for participant in participants]
    if len(set(participant_ids)) != len(participant_ids):
        raise SplitError("Participants must be unique")
    participant_by_id = {participant.participant_id: participant for participant in participants}
    ordered_ids = sorted(participant_ids)
    item_total_cents = sum(item.total_cents for item in items)
    for item in items:
        _validate_amount("item total", item.total_cents)

    allocations: dict[int, Allocation] = {}
    if mode == "items":
        subtotal_by_participant: dict[int, int] = dict.fromkeys(ordered_ids, 0)
        unassigned: list[int] = []
        for item in items:
            sharers = sorted(shares_by_item.get(item.item_id, set()))
            if not sharers:
                unassigned.append(item.item_id)
                continue
            unknown = [pid for pid in sharers if pid not in participant_by_id]
            if unknown:
                raise SplitError("An item references a participant outside this receipt")
            shares = allocate_proportionally(item.total_cents, [1] * len(sharers))
            for participant_id, amount in zip(sharers, shares, strict=True):
                subtotal_by_participant[participant_id] += amount
        if unassigned:
            raise SplitError(
                f"{len(unassigned)} item(s) have no sharers",
                unassigned_item_ids=unassigned,
            )
        if item_total_cents + tax_cents + tip_cents != total_cents:
            raise SplitError(
                "Receipt totals do not balance: item total plus tax and tip must equal the total"
            )
        subtotal = [subtotal_by_participant[pid] for pid in ordered_ids]
        tax_shares = allocate_proportionally(tax_cents, subtotal)
        tip_shares = allocate_proportionally(tip_cents, subtotal)
    else:
        subtotal_total = total_cents - tax_cents - tip_cents
        if subtotal_total < 0:
            raise SplitError("Tax and tip cannot exceed the receipt total")
        equal_weights = [1] * len(ordered_ids)
        subtotal = allocate_proportionally(subtotal_total, equal_weights)
        tax_shares = allocate_proportionally(tax_cents, equal_weights)
        tip_shares = allocate_proportionally(tip_cents, equal_weights)
        if item_total_cents + tax_cents + tip_cents != total_cents:
            raise SplitError(
                "Receipt totals do not balance: item total plus tax and tip must equal the total"
            )

    for index, participant_id in enumerate(ordered_ids):
        participant = participant_by_id[participant_id]
        line_total = subtotal[index] + tax_shares[index] + tip_shares[index]
        allocations[participant_id] = Allocation(
            participant_id=participant_id,
            display_name=participant.display_name,
            is_guest=participant.is_guest,
            subtotal_cents=subtotal[index],
            tax_cents=tax_shares[index],
            tip_cents=tip_shares[index],
            total_cents=line_total,
        )

    result_allocations = tuple(allocations[pid] for pid in ordered_ids)
    if sum(allocation.total_cents for allocation in result_allocations) != total_cents:
        raise SplitError("Allocation total does not match the receipt total")
    return SplitResult(
        allocations=result_allocations,
        item_total_cents=item_total_cents,
        tax_cents=tax_cents,
        tip_cents=tip_cents,
        total_cents=total_cents,
        mode=mode,
    )
