"""The demo seed: right size, deterministic, internally consistent, fake-only, anchors intact."""

from datetime import date

from copilot.demo.identities import DEMO_SHOP_ID, OTHER_SHOP_ID, demo_context
from copilot.demo.seed import DEFAULT_TODAY
from copilot.tools.availability import check_availability
from copilot.tools.dead_stock import get_dead_stock
from copilot.tools.schemas import CheckAvailabilityInput, GetDeadStockInput


def one(conn, query, **params):
    return conn.execute(query, params).fetchone()[0]


def test_seed_is_deterministic(seeded):
    first, second = seeded["fingerprints"]
    assert first == second


def test_size_matches_brief(seeded, admin_conn):
    s = DEMO_SHOP_ID
    assert one(admin_conn, "SELECT count(*) FROM outlets WHERE shop_id = %(s)s", s=s) == 4
    assert (
        one(
            admin_conn,
            "SELECT count(*) FROM product_variations v JOIN products p ON p.id = v.product_id "
            "WHERE p.shop_id = %(s)s",
            s=s,
        )
        == 200
    )
    assert one(admin_conn, "SELECT count(*) FROM bookings WHERE shop_id = %(s)s", s=s) == 500


def test_no_day_is_overbooked(seeded, admin_conn):
    overbooked = one(
        admin_conn,
        """
        SELECT count(*) FROM (
            SELECT bi.variation_id, d
            FROM booking_items bi
            CROSS JOIN LATERAL generate_series(bi.from_date, bi.to_date, '1 day') d
            WHERE bi.shop_id = %(s)s AND bi.status IN
                  ('draft','confirmed','pickup_pending','rented','return_pending','overdue')
            GROUP BY bi.variation_id, d
            HAVING sum(bi.quantity) > (SELECT quantity FROM product_variations
                                       WHERE id = bi.variation_id)
        ) x
        """,
        s=DEMO_SHOP_ID,
    )
    assert overbooked == 0


def test_no_item_is_booked_before_it_was_added(seeded, admin_conn):
    early = one(
        admin_conn,
        "SELECT count(*) FROM booking_items bi JOIN product_variations v ON v.id = bi.variation_id "
        "WHERE bi.shop_id = %(s)s AND bi.from_date <= v.created_at::date",
        s=DEMO_SHOP_ID,
    )
    assert early == 0


def test_contact_details_are_obviously_fake(seeded, admin_conn):
    shops = [DEMO_SHOP_ID, OTHER_SHOP_ID]
    real_looking = one(
        admin_conn,
        r"SELECT count(*) FROM customers WHERE shop_id = ANY(%(shops)s) AND "
        r"(phone !~ '^\+91-00000-\d{5}$' OR (email IS NOT NULL AND email !~ '\.invalid$'))",
        shops=shops,
    )
    assert real_looking == 0
    assert (
        one(
            admin_conn,
            r"SELECT count(*) FROM users WHERE shop_id = ANY(%(shops)s) "
            r"AND email !~ '\.invalid$'",
            shops=shops,
        )
        == 0
    )


def test_data_has_realistic_variety(seeded, admin_conn):
    statuses = dict(
        admin_conn.execute(
            "SELECT status::text, count(*) FROM booking_items WHERE shop_id = %(s)s GROUP BY 1",
            {"s": DEMO_SHOP_ID},
        ).fetchall()
    )
    assert {"returned", "confirmed", "rented", "cancelled"} <= set(statuses)
    per_branch = admin_conn.execute(
        "SELECT count(*) FROM booking_items WHERE shop_id = %(s)s GROUP BY outlet_id",
        {"s": DEMO_SHOP_ID},
    ).fetchall()
    assert len(per_branch) == 4 and min(n for (n,) in per_branch) > 60


# --- anchors: the facts evals/questions.yaml relies on ------------------------


async def test_anchor_availability_on_20_dec_at_branch_2(seeded, ro_db):
    out = await check_availability(
        ro_db,
        demo_context(),
        CheckAvailabilityInput(
            item_or_category="bridal",
            date_from=date(2026, 12, 20),
            date_to=date(2026, 12, 20),
            branch="Branch 2",
        ),
    )
    items = {i.product: i for i in out.items}
    royal = items["Royal Maroon Bridal Lehenga"]
    assert not royal.available
    assert royal.conflicting_bookings == [seeded["numbers"]["royal_maroon"]]
    assert items["Peach Floral Bridal Lehenga"].available
    assert items["Kundan Bridal Jewellery Set"].free_units == 1
    assert items["Temple Bridal Jewellery Set"].free_units == 2


async def test_anchor_states(seeded, ro_db):
    out = await check_availability(
        ro_db,
        demo_context(),
        CheckAvailabilityInput(
            item_or_category="ivory pearl gown",
            date_from=date(2026, 12, 20),
            date_to=date(2026, 12, 20),
        ),
    )
    assert out.items[0].reason == "Every unit of this item is in maintenance/cleaning (1 unit(s))"

    sherwanis = await check_availability(
        ro_db,
        demo_context(),
        CheckAvailabilityInput(
            item_or_category="sherwani", date_from=date(2026, 12, 20), date_to=date(2026, 12, 20)
        ),
    )
    names = {i.product: i for i in sherwanis.items}
    assert "Emerald Silk Sherwani" not in names  # retired
    assert names["Navy Velvet Sherwani"].reason == "Item is withdrawn from rental"


async def test_anchor_dead_stock(seeded, ro_db):
    out = await get_dead_stock(
        ro_db, demo_context(), GetDeadStockInput(days=60, limit=200), today=DEFAULT_TODAY
    )
    items = {i.product: i for i in out.items}
    assert items["Vintage Gold Kanjeevaram Saree"].days_idle == 100
    assert items["Champagne Trail Gown"].last_rented_on is None
    assert items["Champagne Trail Gown"].days_idle == 240  # owned since history began
    # ~240 rentals in the last 60 days over 200 items leaves a large idle share
    # (e^-1.2 ~ 30% even with uniform demand). Guard the range, not a number.
    assert 20 <= out.total_dead_items <= 120


async def test_other_tenant_lookalike_is_invisible(seeded, ro_db):
    out = await check_availability(
        ro_db,
        demo_context(),
        CheckAvailabilityInput(
            item_or_category="royal maroon",
            date_from=date(2026, 12, 20),
            date_to=date(2026, 12, 20),
        ),
    )
    assert [i.sku.startswith("DBR-") for i in out.items] == [True]
