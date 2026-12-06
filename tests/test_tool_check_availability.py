from datetime import date

import pytest
from pydantic import ValidationError

from copilot.errors import ForbiddenError
from copilot.tools.availability import check_availability
from copilot.tools.schemas import CheckAvailabilityInput
from tests.factories import make_world

D = lambda day: date(2026, 12, day)  # noqa: E731


def ask(what, start, end=None, branch=None, quantity=1):
    return CheckAvailabilityInput(
        item_or_category=what,
        date_from=D(start),
        date_to=D(end or start),
        branch=branch,
        quantity=quantity,
    )


def by_product(out):
    return {item.product: item for item in out.items}


@pytest.fixture
def world(admin_conn):
    return make_world(admin_conn)


async def test_free_and_booked_items(ro_db, world):
    free = world.item("Pastel Lehenga", outlet="BR2")
    booked = world.item("Royal Lehenga", outlet="BR2")
    number, _ = world.book(booked, D(18), D(21))
    world.book(free, D(10), D(19))  # ends before the window

    out = await check_availability(ro_db, world.admin(), ask("lehenga", 20, branch="Branch 2"))
    items = by_product(out)
    assert items["Pastel Lehenga"].available and items["Pastel Lehenga"].free_units == 1
    assert not items["Royal Lehenga"].available
    assert items["Royal Lehenga"].reason == "Item is already booked for these dates"
    assert items["Royal Lehenga"].conflicting_bookings == [number]
    assert (out.matched_items, out.available_items) == (2, 1)
    assert out.items[0].product == "Pastel Lehenga"  # available first


@pytest.mark.parametrize("status", ["returned", "cancelled"])
async def test_returned_and_cancelled_lines_do_not_block(ro_db, world, status):
    pv = world.item("Royal Lehenga", outlet="BR1")
    world.book(pv, D(18), D(21), status=status)
    out = await check_availability(ro_db, world.admin(), ask("royal", 20))
    assert out.items[0].available


@pytest.mark.parametrize(
    "status", ["draft", "pickup_pending", "rented", "return_pending", "overdue"]
)
async def test_every_blocking_status_blocks(ro_db, world, status):
    pv = world.item("Royal Lehenga", outlet="BR1")
    world.book(pv, D(18), D(21), status=status)
    out = await check_availability(ro_db, world.admin(), ask("royal", 20))
    assert not out.items[0].available


async def test_multi_unit_item_partial_availability(ro_db, world):
    pv = world.item("Kundan Set", outlet="BR2", category="Bridal Jewellery Set", quantity=3)
    world.book(pv, D(19), D(20), quantity=2)
    one = await check_availability(ro_db, world.admin(), ask("kundan", 20))
    assert one.items[0].available and one.items[0].free_units == 1
    two = await check_availability(ro_db, world.admin(), ask("kundan", 20, quantity=2))
    assert not two.items[0].available
    assert two.items[0].reason == "Only 1 unit(s) of this item are free for these dates"


async def test_maintenance_blocks_units_and_counts_return_quantity(ro_db, world):
    pv = world.item("Ivory Gown", outlet="BR1", quantity=3)
    _, returned_line = world.book(pv, D(1), D(2), quantity=2, status="returned")
    world.maintenance(pv[1], task_type="cleaning", booking_item_id=returned_line)  # 2 units
    world.maintenance(pv[1], status="completed")  # closed: ignored
    out = await check_availability(ro_db, world.admin(), ask("ivory", 20, quantity=2))
    item = out.items[0]
    assert item.units_in_repair == 2 and not item.available
    assert item.reason == (
        "Only 1 unit(s) of this item are free for these dates "
        "(2 unit(s) currently in maintenance/cleaning)"
    )


async def test_withdrawn_and_in_transfer_are_listed_unavailable_retired_is_hidden(ro_db, world):
    world.item("Gown Withdrawn", outlet="BR1", is_available=False)
    world.item("Gown Moving", outlet="BR1", status="in_transfer")
    world.item("Gown Retired", outlet="BR1", status="retired")
    items = by_product(await check_availability(ro_db, world.admin(), ask("gown", 20)))
    assert set(items) == {"Gown Withdrawn", "Gown Moving"}
    assert items["Gown Withdrawn"].reason == "Item is withdrawn from rental"
    assert (
        items["Gown Moving"].reason == "Item is currently marked 'in transfer' and cannot be booked"
    )


async def test_booking_from_items_old_branch_still_counts_after_transfer(ro_db, world):
    pv = world.item("Royal Lehenga", outlet="BR2")
    world.book(pv, D(18), D(21), outlet="BR1")  # line's outlet frozen at the old branch
    out = await check_availability(ro_db, world.manager("BR2"), ask("royal", 20))
    assert not out.items[0].available


async def test_staff_scope_and_refusal(ro_db, world):
    world.item("Lehenga One", outlet="BR1")
    world.item("Lehenga Two", outlet="BR2")
    out = await check_availability(ro_db, world.staff("BR1"), ask("lehenga", 20))
    assert [i.product for i in out.items] == ["Lehenga One"]
    with pytest.raises(ForbiddenError):
        await check_availability(ro_db, world.staff("BR1"), ask("lehenga", 20, branch="BR2"))


async def test_other_tenants_bookings_never_affect_answers(ro_db, world, admin_conn):
    mine = world.item("Royal Lehenga", outlet="BR1")
    other = make_world(admin_conn, shop_name="Rival")
    theirs = other.item("Royal Lehenga", outlet="BR1")
    other.book(theirs, D(18), D(21))
    out = await check_availability(ro_db, world.admin(), ask("royal", 20))
    assert out.matched_items == 1 and out.items[0].available
    assert mine  # only our item was considered


async def test_no_match_suggests_categories(ro_db, world):
    world.item("Royal Lehenga", outlet="BR1")
    out = await check_availability(ro_db, world.admin(), ask("tuxedo", 20))
    assert out.matched_items == 0 and out.category_suggestions == ["Bridal Lehenga"]


def test_invalid_date_ranges_are_rejected():
    with pytest.raises(ValidationError, match="before pickup"):
        ask("x", 20, 18)
    with pytest.raises(ValidationError, match="365 days"):
        CheckAvailabilityInput(
            item_or_category="x", date_from=date(2026, 1, 1), date_to=date(2027, 1, 1)
        )
