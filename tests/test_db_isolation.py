"""The database layer alone (no tool code) keeps tenants and branches apart."""

import uuid

import psycopg
import pytest

from copilot.context import Role, TenantContext
from tests.factories import make_world


async def test_readonly_role_cannot_read_rentque_tables(ro_url):
    async with await psycopg.AsyncConnection.connect(ro_url) as conn:
        for table in ("shops", "customers", "bookings", "product_variations", "users"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await conn.execute(f"SELECT 1 FROM public.{table} LIMIT 1")
            await conn.rollback()


async def test_readonly_role_cannot_write(ro_url, admin_conn):
    world = make_world(admin_conn)
    async with await psycopg.AsyncConnection.connect(ro_url) as conn:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            await conn.execute("CREATE TEMP TABLE x (id int)")
        await conn.rollback()
        await conn.execute("SELECT set_config('app.shop_id', %s, false)", (str(world.shop_id),))
        with pytest.raises(
            (psycopg.errors.ReadOnlySqlTransaction, psycopg.errors.InsufficientPrivilege)
        ):
            await conn.execute("DELETE FROM copilot.outlets")


async def test_views_return_nothing_without_a_scope(ro_url, admin_conn):
    make_world(admin_conn)
    async with await psycopg.AsyncConnection.connect(ro_url) as conn:
        for view in ("outlets", "products", "product_variations", "booking_items", "bookings"):
            cur = await conn.execute(f"SELECT count(*) FROM copilot.{view}")
            assert (await cur.fetchone()) == (0,), view


async def test_views_never_expose_pii_or_cost_columns(ro_url):
    async with await psycopg.AsyncConnection.connect(ro_url) as conn:
        cur = await conn.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'copilot'"
        )
        columns = {col for _, col in await cur.fetchall()}
    assert not columns & {"phone", "email", "buying_price", "password_hash", "owner_phone"}


async def test_scope_only_shows_own_shop(ro_db, admin_conn):
    mine, theirs = make_world(admin_conn), make_world(admin_conn, shop_name="Other Shop")
    mine.item("Royal Lehenga", outlet="BR1")
    theirs.item("Royal Lehenga", outlet="BR1")
    theirs.item("Secret Gown", outlet="BR2")

    rows = await ro_db.fetch_all(
        mine.admin(), "SELECT p.name FROM copilot.products p ORDER BY p.name"
    )
    assert [r["name"] for r in rows] == ["Royal Lehenga"]
    outlets = await ro_db.fetch_all(mine.admin(), "SELECT id FROM copilot.outlets")
    assert {r["id"] for r in outlets} == set(mine.outlets.values())


async def test_outlet_scope_narrows_items_for_staff(ro_db, admin_conn):
    world = make_world(admin_conn)
    _, v1 = world.item("Lehenga A", outlet="BR1")
    pv2 = world.item("Lehenga B", outlet="BR2")
    world.book(pv2, *_dates())

    staff = world.staff("BR1")
    items = await ro_db.fetch_all(staff, "SELECT id FROM copilot.product_variations")
    assert [r["id"] for r in items] == [v1]
    lines = await ro_db.fetch_all(staff, "SELECT id FROM copilot.booking_items")
    assert lines == []  # BR2's bookings are invisible to a BR1 staff member


async def test_staff_without_outlet_sees_no_items(ro_db, admin_conn):
    world = make_world(admin_conn)
    world.item("Lehenga A", outlet="BR1")
    rows = await ro_db.fetch_all(world.staff(None), "SELECT id FROM copilot.product_variations")
    assert rows == []


async def test_forged_shop_id_in_context_sees_nothing(ro_db, admin_conn):
    world = make_world(admin_conn)
    world.item("Lehenga A", outlet="BR1")
    stranger = TenantContext(shop_id=uuid.uuid4(), user_id=uuid.uuid4(), role=Role.ADMIN)
    assert await ro_db.fetch_all(stranger, "SELECT id FROM copilot.products") == []


async def test_scope_does_not_leak_between_pooled_transactions(ro_db, admin_conn):
    world = make_world(admin_conn)
    world.item("Lehenga A", outlet="BR1")
    await ro_db.fetch_all(world.admin(), "SELECT 1")
    async with ro_db._pool.connection() as conn:  # a raw pooled connection, no scope set
        cur = await conn.execute("SELECT count(*) AS n FROM copilot.products")
        assert (await cur.fetchone())["n"] == 0


def _dates():
    from datetime import date

    return date(2026, 12, 20), date(2026, 12, 22)


async def test_readonly_role_defaults(ro_url):
    # A runaway query must fail fast instead of hanging a chat (decisions.md D6).
    async with await psycopg.AsyncConnection.connect(ro_url) as conn:
        timeout = await (await conn.execute("SHOW statement_timeout")).fetchone()
        read_only = await (await conn.execute("SHOW default_transaction_read_only")).fetchone()
    assert timeout == ("5s",) and read_only == ("on",)
