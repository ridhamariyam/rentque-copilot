from datetime import date, timedelta

import pytest

from copilot.errors import ForbiddenError
from copilot.tools.dead_stock import get_dead_stock
from copilot.tools.schemas import GetDeadStockInput
from tests.factories import make_world

TODAY = date(2026, 12, 5)
LONG_AGO = TODAY - timedelta(days=400)


def ago(days):
    return TODAY - timedelta(days=days)


def ask(days=60, branch=None, category=None):
    return GetDeadStockInput(days=days, branch=branch, category=category)


async def dead(ro_db, ctx, inp=None):
    out = await get_dead_stock(ro_db, ctx, inp or ask(), today=TODAY)
    return out, {item.product: item for item in out.items}


@pytest.fixture
def world(admin_conn):
    return make_world(admin_conn)


async def test_never_rented_old_item_is_dead_since_it_was_added(ro_db, world):
    world.item("Dusty Gown", outlet="BR1", created_on=ago(90))
    _, items = await dead(ro_db, world.admin())
    assert items["Dusty Gown"].last_rented_on is None and items["Dusty Gown"].days_idle == 90


async def test_window_boundary(ro_db, world):
    # Window = last 60 days including today = [ago(59), today].
    edge_in = world.item("Rented 59 days ago", outlet="BR1", created_on=LONG_AGO)
    world.book(edge_in, ago(62), ago(59), status="returned")
    edge_out = world.item("Rented 60 days ago", outlet="BR1", created_on=LONG_AGO)
    world.book(edge_out, ago(63), ago(60), status="returned")
    _, items = await dead(ro_db, world.admin())
    assert "Rented 59 days ago" not in items
    assert items["Rented 60 days ago"].days_idle == 60
    assert items["Rented 60 days ago"].last_rented_on == ago(60)


async def test_new_items_are_not_dead_yet(ro_db, world):
    world.item("New Arrival", outlet="BR1", created_on=ago(10))
    world.item("Exactly 60 days old", outlet="BR1", created_on=ago(60))
    _, items = await dead(ro_db, world.admin())
    assert "New Arrival" not in items and "Exactly 60 days old" in items


async def test_retired_and_inactive_are_excluded(ro_db, world):
    world.item("Retired Gown", outlet="BR1", status="retired", created_on=LONG_AGO)
    world.item("Hidden Gown", outlet="BR1", product_active=False, created_on=LONG_AGO)
    _, items = await dead(ro_db, world.admin())
    assert not items


async def test_draft_and_cancelled_bookings_are_not_rentals(ro_db, world):
    pv = world.item("Never Went Out", outlet="BR1", created_on=LONG_AGO)
    world.book(pv, ago(5), ago(3), status="cancelled")
    world.book(pv, ago(9), ago(8), status="draft")
    _, items = await dead(ro_db, world.admin())
    assert items["Never Went Out"].last_rented_on is None


async def test_overdue_item_is_still_out_so_not_dead(ro_db, world):
    pv = world.item("Late Return", outlet="BR1", created_on=LONG_AGO)
    world.book(pv, ago(100), ago(90), status="overdue")
    _, items = await dead(ro_db, world.admin())
    assert "Late Return" not in items


async def test_future_booking_is_flagged_but_item_still_dead(ro_db, world):
    pv = world.item("Booked Next Week", outlet="BR1", created_on=LONG_AGO)
    world.book(pv, TODAY + timedelta(days=7), TODAY + timedelta(days=9))
    _, items = await dead(ro_db, world.admin())
    assert items["Booked Next Week"].has_upcoming_booking


async def test_sorted_longest_idle_first_and_filtered(ro_db, world):
    a = world.item("Lehenga A", outlet="BR1", created_on=LONG_AGO)
    world.book(a, ago(80), ago(70), status="returned")
    world.item("Lehenga B", outlet="BR2", created_on=LONG_AGO)
    world.item("Saree C", outlet="BR1", category="Bridal Saree", created_on=LONG_AGO)

    out, _ = await dead(ro_db, world.admin())
    assert [i.days_idle for i in out.items] == sorted(
        (i.days_idle for i in out.items), reverse=True
    )
    assert out.total_dead_items == 3

    _, items = await dead(ro_db, world.admin(), ask(branch="BR1", category="lehenga"))
    assert set(items) == {"Lehenga A"}


async def test_staff_scope(ro_db, world):
    world.item("Mine", outlet="BR1", created_on=LONG_AGO)
    world.item("Theirs", outlet="BR2", created_on=LONG_AGO)
    _, items = await dead(ro_db, world.staff("BR1"))
    assert set(items) == {"Mine"}
    with pytest.raises(ForbiddenError):
        await dead(ro_db, world.staff("BR1"), ask(branch="Branch 2"))
