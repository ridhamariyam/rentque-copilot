"""Shared fixtures: a freshly built local test database, admin + read-only access.

The database named by TEST_ADMIN_DATABASE_URL is wiped and rebuilt once per
test session (schema subset, copilot views, read-only role). Tests isolate
from each other by creating their own shop: the views scope everything by
shop, so no per-test cleanup is needed.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator

import psycopg
import pytest
from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo

from copilot.db import ReadOnlyDB
from copilot.demo.identities import DEMO_SHOP_ID
from copilot.demo.seed import DEFAULT_TODAY, seed
from copilot.demo.setup_db import RO_ROLE, setup_database

load_dotenv()


@pytest.fixture(scope="session")
def test_admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL")
    if not url:
        pytest.skip("TEST_ADMIN_DATABASE_URL not set; see .env.example")
    return url


@pytest.fixture(scope="session")
def ro_password() -> str:
    return os.environ["COPILOT_RO_PASSWORD"]


@pytest.fixture(scope="session")
def prepared_db(test_admin_url: str, ro_password: str) -> str:
    setup_database(test_admin_url, ro_password)
    return test_admin_url


@pytest.fixture(scope="session")
def ro_url(prepared_db: str, ro_password: str) -> str:
    return make_conninfo(prepared_db, user=RO_ROLE, password=ro_password)


@pytest.fixture(scope="session")
async def ro_db(ro_url: str) -> AsyncIterator[ReadOnlyDB]:
    db = await ReadOnlyDB.connect(ro_url)
    yield db
    await db.close()


@pytest.fixture
def admin_conn(prepared_db: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(prepared_db, autocommit=True) as conn:
        yield conn


FINGERPRINT_SQL = """
    SELECT md5(string_agg(x, '|' ORDER BY x)) FROM (
        SELECT v.sku || v.rent_price || v.quantity || v.status
               || coalesce(v.outlet_id::text, '') AS x
        FROM product_variations v JOIN products p ON p.id = v.product_id WHERE p.shop_id = %(s)s
        UNION ALL
        SELECT b.booking_number || bi.from_date || bi.to_date || bi.status || bi.variation_id
        FROM booking_items bi JOIN bookings b ON b.id = bi.booking_id WHERE b.shop_id = %(s)s
    ) t
"""


@pytest.fixture(scope="session")
def seeded(prepared_db):
    """Seed the test DB once. Seeds twice (first run rolled back) to capture determinism."""
    fingerprints = []
    with psycopg.connect(prepared_db, autocommit=True) as conn:
        for keep in (False, True):
            # The first run happens inside a transaction that is always rolled
            # back (seed()'s own transaction becomes a savepoint within it).
            with conn.transaction(force_rollback=not keep):
                numbers = seed(conn, DEFAULT_TODAY)
                fingerprints.append(
                    conn.execute(FINGERPRINT_SQL, {"s": DEMO_SHOP_ID}).fetchone()[0]
                )
    return {"numbers": numbers, "fingerprints": fingerprints}
