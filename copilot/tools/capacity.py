"""A line-by-line port of Rentque's capacity check (src/server/bookings/availability.ts).

Rentque decides whether an item can be booked with `computeCapacity` and
explains a refusal with `capacityReason`. The copilot must give the same
answer the booking screen would, so this module reproduces both exactly,
including their quirks. tests/test_capacity_parity.py pins every rule.
See docs/decisions.md (D3) for why this is a port and what replaces it later.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

#: Rentque's `BLOCKING_STATUSES` (src/lib/booking-state.ts): booking lines that
#: hold stock. `returned` and `cancelled` do not.
BLOCKING_STATUSES: tuple[str, ...] = (
    "draft",
    "confirmed",
    "pickup_pending",
    "rented",
    "return_pending",
    "overdue",
)

#: Rentque's `HARD_BLOCKED_VARIATION_STATUSES`: never bookable, whatever the dates.
HARD_BLOCKED_STATUSES: tuple[str, ...] = ("retired", "in_transfer")


@dataclass(frozen=True)
class VariationState:
    status: str
    is_available: bool
    quantity: int
    #: Units tied up in open maintenance/cleaning tasks (`getMaintenanceBlockedQuantity`).
    blocked_for_repair: int


@dataclass(frozen=True)
class BookingLine:
    """An existing blocking booking line that overlaps the requested window."""

    booking_number: str
    from_date: date
    to_date: date
    quantity: int


@dataclass(frozen=True)
class CapacityOutcome:
    fits: bool
    capacity: int
    peak_usage: int
    peak_day: date | None
    conflicting_booking_numbers: tuple[str, ...]
    blocked_for_repair: int
    hard_block_reason: str | None


def _each_day(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def compute_capacity(
    variation: VariationState,
    date_from: date,
    date_to: date,
    quantity: int,
    lines: list[BookingLine],
) -> CapacityOutcome:
    """Port of `computeCapacity` for a single request.

    Usage is summed per day over every day of each overlapping booking line
    plus the request itself, and the busiest day is compared with capacity.
    (Days outside the window can never be the peak: a line that covers one
    also covers the window edge next to it. A parity test pins this.)
    """
    if variation.status in HARD_BLOCKED_STATUSES:
        # JS `.replace("_", " ")` replaces only the first underscore.
        label = variation.status.replace("_", " ", 1)
        return _blocked(f"Item is currently marked '{label}' and cannot be booked")
    if not variation.is_available:
        return _blocked("Item is withdrawn from rental")

    blocked = variation.blocked_for_repair
    capacity = max(0, max(1, variation.quantity or 1) - blocked)

    usage: dict[date, int] = {}
    bookings_by_day: dict[date, set[str]] = {}
    for line in lines:
        for day in _each_day(line.from_date, line.to_date):
            usage[day] = usage.get(day, 0) + line.quantity
            bookings_by_day.setdefault(day, set()).add(line.booking_number)
    for day in _each_day(date_from, date_to):
        usage[day] = usage.get(day, 0) + quantity

    # Insertion order + strict ">" reproduces which day JS picks on ties.
    peak_day: date | None = None
    peak = 0
    for day, used in usage.items():
        if used > peak:
            peak, peak_day = used, day

    fits = peak <= capacity
    conflicts: tuple[str, ...] = ()
    if not fits and peak_day is not None:
        conflicts = tuple(sorted(bookings_by_day.get(peak_day, set())))
    return CapacityOutcome(fits, capacity, peak, peak_day, conflicts, blocked, None)


def _blocked(reason: str) -> CapacityOutcome:
    return CapacityOutcome(False, 0, 0, None, (), 0, reason)


def free_units(outcome: CapacityOutcome, requested: int) -> int:
    """Units still free on the busiest day, before this request (`capacityReason`'s `free`)."""
    if outcome.hard_block_reason:
        return 0
    return max(0, outcome.capacity - (outcome.peak_usage - requested))


def capacity_reason(outcome: CapacityOutcome, requested: int) -> str:
    """Port of `capacityReason`: Rentque's explanation for an unavailable item."""
    if outcome.hard_block_reason:
        return outcome.hard_block_reason
    free = free_units(outcome, requested)
    if outcome.capacity <= 0 and outcome.blocked_for_repair > 0:
        return (
            "Every unit of this item is in maintenance/cleaning "
            f"({outcome.blocked_for_repair} unit(s))"
        )
    note = (
        f" ({outcome.blocked_for_repair} unit(s) currently in maintenance/cleaning)"
        if outcome.blocked_for_repair > 0
        else ""
    )
    if free <= 0:
        return f"Item is already booked for these dates{note}"
    return f"Only {free} unit(s) of this item are free for these dates{note}"
