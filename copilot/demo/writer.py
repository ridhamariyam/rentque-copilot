"""Row-insert helpers for the LOCAL demo seed and the test fixtures.

They write to Rentque's real table shapes (db/rentque_schema.sql) through
an admin connection, filling only the columns the copilot reads plus what
the schema requires. Each returns the new row's id.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

import psycopg


def new_id() -> uuid.UUID:
    return uuid.uuid4()


def insert_shop(conn: psycopg.Connection, *, name: str, id: uuid.UUID | None = None) -> uuid.UUID:
    shop_id = id or new_id()
    slug = shop_id.hex[:12]
    conn.execute(
        "INSERT INTO shops (id, name, email, phone, is_demo) VALUES (%s, %s, %s, %s, true)",
        # Reserved `.invalid` TLD and an all-zero number: never a real contact.
        (shop_id, name, f"shop-{slug}@demo.invalid", f"+91-00000-{slug[:5]}"),
    )
    return shop_id


def insert_outlet(
    conn: psycopg.Connection,
    *,
    shop_id: uuid.UUID,
    name: str,
    code: str,
    id: uuid.UUID | None = None,
    is_active: bool = True,
) -> uuid.UUID:
    outlet_id = id or new_id()
    conn.execute(
        "INSERT INTO outlets (id, shop_id, name, code, is_active) VALUES (%s, %s, %s, %s, %s)",
        (outlet_id, shop_id, name, code, is_active),
    )
    return outlet_id


def insert_user(
    conn: psycopg.Connection,
    *,
    shop_id: uuid.UUID,
    role: str,
    first_name: str,
    last_name: str,
    email: str,
    outlet_id: uuid.UUID | None = None,
    id: uuid.UUID | None = None,
) -> uuid.UUID:
    user_id = id or new_id()
    conn.execute(
        "INSERT INTO users (id, shop_id, outlet_id, role, first_name, last_name, email, "
        "password_hash) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        # '!' is not a valid bcrypt hash, so these accounts can never log in.
        (user_id, shop_id, outlet_id, role, first_name, last_name, email, "!"),
    )
    return user_id


def insert_category(
    conn: psycopg.Connection, *, shop_id: uuid.UUID, name: str, id: uuid.UUID | None = None
) -> uuid.UUID:
    category_id = id or new_id()
    conn.execute(
        "INSERT INTO categories (id, shop_id, name) VALUES (%s, %s, %s)",
        (category_id, shop_id, name),
    )
    return category_id


def insert_product(
    conn: psycopg.Connection,
    *,
    shop_id: uuid.UUID,
    category_id: uuid.UUID,
    name: str,
    description: str | None = None,
    is_active: bool = True,
    id: uuid.UUID | None = None,
) -> uuid.UUID:
    product_id = id or new_id()
    conn.execute(
        "INSERT INTO products (id, shop_id, category_id, name, description, is_active) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (product_id, shop_id, category_id, name, description, is_active),
    )
    return product_id


def insert_variation(
    conn: psycopg.Connection,
    *,
    product_id: uuid.UUID,
    outlet_id: uuid.UUID | None,
    sku: str,
    rent_price: Decimal,
    color: str | None = None,
    size: str | None = None,
    quantity: int = 1,
    status: str = "available",
    is_available: bool = True,
    buying_price: Decimal | None = None,
    created_at: datetime | None = None,
    id: uuid.UUID | None = None,
) -> uuid.UUID:
    variation_id = id or new_id()
    conn.execute(
        "INSERT INTO product_variations (id, product_id, outlet_id, color, size, rent_price, "
        "buying_price, quantity, sku, barcode, status, is_available, created_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, coalesce(%s, now()))",
        (
            variation_id, product_id, outlet_id, color, size, rent_price, buying_price,
            quantity, sku, f"BC-{sku}", status, is_available, created_at,
        ),
    )  # fmt: skip
    return variation_id


def insert_customer(
    conn: psycopg.Connection,
    *,
    shop_id: uuid.UUID,
    first_name: str,
    last_name: str,
    phone: str,
    email: str | None = None,
    id: uuid.UUID | None = None,
) -> uuid.UUID:
    customer_id = id or new_id()
    conn.execute(
        "INSERT INTO customers (id, shop_id, first_name, last_name, phone, email) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (customer_id, shop_id, first_name, last_name, phone, email),
    )
    return customer_id


def insert_booking(
    conn: psycopg.Connection,
    *,
    shop_id: uuid.UUID,
    customer_id: uuid.UUID,
    booking_number: str,
    status: str = "confirmed",
    total_amount: Decimal = Decimal("0"),
    security_deposit: Decimal = Decimal("0"),
    payment_status: str = "unpaid",
    created_at: datetime | None = None,
    handled_by_id: uuid.UUID | None = None,
    id: uuid.UUID | None = None,
) -> uuid.UUID:
    booking_id = id or new_id()
    conn.execute(
        "INSERT INTO bookings (id, shop_id, customer_id, booking_number, status, total_amount, "
        "security_deposit, payment_status, created_at, handled_by_id, created_by_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, coalesce(%s, now()), %s, %s)",
        (
            booking_id, shop_id, customer_id, booking_number, status, total_amount,
            security_deposit, payment_status, created_at, handled_by_id, handled_by_id,
        ),
    )  # fmt: skip
    return booking_id


def insert_booking_item(
    conn: psycopg.Connection,
    *,
    shop_id: uuid.UUID,
    booking_id: uuid.UUID,
    product_id: uuid.UUID,
    variation_id: uuid.UUID,
    outlet_id: uuid.UUID | None,
    from_date: date,
    to_date: date,
    rent_amount: Decimal,
    quantity: int = 1,
    status: str = "confirmed",
    id: uuid.UUID | None = None,
) -> uuid.UUID:
    item_id = id or new_id()
    conn.execute(
        "INSERT INTO booking_items (id, booking_id, shop_id, outlet_id, product_id, variation_id, "
        "from_date, to_date, total_days, quantity, rent_amount, gross_rent, status) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            item_id, booking_id, shop_id, outlet_id, product_id, variation_id, from_date,
            to_date, (to_date - from_date).days + 1, quantity, rent_amount,
            rent_amount * quantity, status,
        ),
    )  # fmt: skip
    return item_id


def insert_maintenance_task(
    conn: psycopg.Connection,
    *,
    shop_id: uuid.UUID,
    variation_id: uuid.UUID,
    task_type: str = "maintenance",
    status: str = "pending",
    booking_item_id: uuid.UUID | None = None,
    outlet_id: uuid.UUID | None = None,
) -> uuid.UUID:
    task_id = new_id()
    conn.execute(
        "INSERT INTO maintenance_tasks (id, shop_id, outlet_id, variation_id, booking_id, "
        "task_type, status) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (task_id, shop_id, outlet_id, variation_id, booking_item_id, task_type, status),
    )
    return task_id


def insert_payment(
    conn: psycopg.Connection,
    *,
    shop_id: uuid.UUID,
    outlet_id: uuid.UUID | None,
    booking_id: uuid.UUID,
    amount: Decimal,
    payment_type: str,
    payment_method: str,
    created_at: datetime,
    recorded_by_id: uuid.UUID | None = None,
    id: uuid.UUID | None = None,
) -> uuid.UUID:
    payment_id = id or new_id()
    conn.execute(
        "INSERT INTO payments (id, shop_id, outlet_id, booking_id, amount, payment_type, "
        "payment_method, recorded_by_id, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            payment_id, shop_id, outlet_id, booking_id, amount, payment_type, payment_method,
            recorded_by_id, created_at,
        ),
    )  # fmt: skip
    return payment_id
