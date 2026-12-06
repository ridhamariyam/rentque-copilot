"""Parity with Rentque's `computeCapacity` / `capacityReason` (src/server/bookings/availability.ts).

Each test is one rule of the TypeScript original. Expected reason strings are
copied verbatim from that file: if Rentque changes its wording or rules,
these fail and the port must be updated (see docs/decisions.md D3).
"""

from datetime import date

import pytest

from copilot.tools.capacity import (
    BookingLine,
    VariationState,
    capacity_reason,
    compute_capacity,
    free_units,
)

D = lambda day: date(2026, 12, day)  # noqa: E731


def state(quantity=1, status="available", is_available=True, repair=0):
    return VariationState(status, is_available, quantity, repair)


def line(number, start, end, qty=1):
    return BookingLine(number, D(start), D(end), qty)


@pytest.mark.parametrize(
    ("status", "label"), [("retired", "retired"), ("in_transfer", "in transfer")]
)
def test_hard_blocked_statuses_refuse_whatever_the_dates(status, label):
    outcome = compute_capacity(state(quantity=5, status=status), D(20), D(20), 1, [])
    assert not outcome.fits
    assert capacity_reason(outcome, 1) == f"Item is currently marked '{label}' and cannot be booked"
    assert free_units(outcome, 1) == 0


def test_hard_block_is_checked_before_withdrawn():
    outcome = compute_capacity(state(status="retired", is_available=False), D(20), D(20), 1, [])
    assert "marked 'retired'" in capacity_reason(outcome, 1)


def test_withdrawn_item():
    outcome = compute_capacity(state(is_available=False), D(20), D(20), 1, [])
    assert capacity_reason(outcome, 1) == "Item is withdrawn from rental"


@pytest.mark.parametrize("status", ["rented", "maintenance", "needs_cleaning", "cleaning"])
def test_other_lifecycle_statuses_are_capacity_checked_not_blocked(status):
    assert compute_capacity(state(status=status), D(20), D(20), 1, []).fits


def test_free_single_item():
    outcome = compute_capacity(state(), D(18), D(20), 1, [])
    assert outcome.fits and free_units(outcome, 1) == 1


def test_booked_single_item_names_the_conflict():
    outcome = compute_capacity(state(), D(20), D(20), 1, [line("B-1", 18, 21)])
    assert not outcome.fits
    assert capacity_reason(outcome, 1) == "Item is already booked for these dates"
    assert outcome.conflicting_booking_numbers == ("B-1",)


def test_partial_units():
    lines = [line("B-1", 19, 20, qty=2)]
    assert compute_capacity(state(quantity=3), D(20), D(20), 1, lines).fits
    outcome = compute_capacity(state(quantity=3), D(20), D(20), 2, lines)
    assert not outcome.fits
    assert capacity_reason(outcome, 2) == "Only 1 unit(s) of this item are free for these dates"
    assert free_units(outcome, 2) == 1


def test_capacity_is_per_day_not_sum_of_overlapping_rows():
    # Two bookings overlap the window but not each other: at most 1 unit is
    # out on any day, so a 2-unit item still has one free every day. (The
    # bug Rentque fixed by moving to a per-day calculation.)
    lines = [line("B-1", 18, 19), line("B-2", 21, 22)]
    outcome = compute_capacity(state(quantity=2), D(18), D(22), 1, lines)
    assert outcome.fits and outcome.peak_usage == 2


def test_all_units_in_repair():
    outcome = compute_capacity(state(quantity=1, repair=1), D(20), D(20), 1, [])
    assert capacity_reason(outcome, 1) == (
        "Every unit of this item is in maintenance/cleaning (1 unit(s))"
    )


def test_repair_note_is_appended():
    outcome = compute_capacity(state(quantity=3, repair=1), D(20), D(20), 2, [line("B-1", 20, 20)])
    assert outcome.capacity == 2 and not outcome.fits
    assert capacity_reason(outcome, 2) == (
        "Only 1 unit(s) of this item are free for these dates "
        "(1 unit(s) currently in maintenance/cleaning)"
    )


def test_booked_with_repair_note():
    outcome = compute_capacity(state(quantity=2, repair=1), D(20), D(20), 1, [line("B-1", 20, 20)])
    assert capacity_reason(outcome, 1) == (
        "Item is already booked for these dates (1 unit(s) currently in maintenance/cleaning)"
    )


def test_zero_quantity_counts_as_one_unit():
    assert compute_capacity(state(quantity=0), D(20), D(20), 1, []).fits


def test_more_repair_than_stock_floors_capacity_at_zero():
    assert compute_capacity(state(quantity=1, repair=3), D(20), D(20), 1, []).capacity == 0


def test_days_outside_the_window_never_change_the_verdict():
    # A fetched line always overlaps the window, so any day it covers outside
    # the window is matched by a window-edge day with at least the same usage.
    lines = [line("B-1", 10, 20, qty=1), line("B-2", 15, 20, qty=1), line("B-3", 21, 30, qty=1)]
    outcome = compute_capacity(state(quantity=3), D(20), D(21), 1, lines)
    assert outcome.peak_day in (D(20), D(21))
    assert outcome.fits and free_units(outcome, 1) == 1


def test_conflicts_are_only_bookings_on_the_peak_day():
    lines = [line("B-1", 18, 18), line("B-2", 20, 20), line("B-3", 20, 21)]
    outcome = compute_capacity(state(quantity=2), D(18), D(21), 1, lines)
    assert not outcome.fits
    assert outcome.peak_day == D(20)
    assert outcome.conflicting_booking_numbers == ("B-2", "B-3")
