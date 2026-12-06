"""A tiny, explicit test world: one shop with named branches, plus contexts for its users."""

from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal

import psycopg

from copilot.config import BUSINESS_TIME_ZONE
from copilot.context import Role, TenantContext
from copilot.demo import writer

_sku_counter = itertools.count(1)
_booking_counter = itertools.count(1)


@dataclass
class World:
    conn: psycopg.Connection
    shop_id: uuid.UUID
    outlets: dict[str, uuid.UUID]
    categories: dict[str, uuid.UUID] = field(default_factory=dict)
    customer_id: uuid.UUID | None = None

    # --- identities -----------------------------------------------------
    def admin(self) -> TenantContext:
        return TenantContext(shop_id=self.shop_id, user_id=uuid.uuid4(), role=Role.ADMIN)

    def manager(self, outlet_code: str) -> TenantContext:
        return TenantContext(
            shop_id=self.shop_id,
            user_id=uuid.uuid4(),
            role=Role.MANAGER,
            outlet_id=self.outlets[outlet_code],
        )

    def staff(self, outlet_code: str | None) -> TenantContext:
        return TenantContext(
            shop_id=self.shop_id,
            user_id=uuid.uuid4(),
            role=Role.STAFF,
            outlet_id=self.outlets[outlet_code] if outlet_code else None,
        )

    # --- data -------------------------------------------------------------
    def category(self, name: str) -> uuid.UUID:
        if name not in self.categories:
            self.categories[name] = writer.insert_category(
                self.conn, shop_id=self.shop_id, name=name
            )
        return self.categories[name]

    def item(
        self,
        name: str,
        *,
        outlet: str,
        category: str = "Bridal Lehenga",
        quantity: int = 1,
        status: str = "available",
        is_available: bool = True,
        color: str | None = "Maroon",
        size: str | None = "M",
        rent_price: str = "15000",
        product_active: bool = True,
        created_on: date | None = None,
    ) -> tuple[uuid.UUID, uuid.UUID]:
        """Insert a product with one physical variation. Returns (product_id, variation_id)."""
        product_id = writer.insert_product(
            self.conn,
            shop_id=self.shop_id,
            category_id=self.category(category),
            name=name,
            is_active=product_active,
        )
        variation_id = writer.insert_variation(
            self.conn,
            product_id=product_id,
            outlet_id=self.outlets[outlet],
            sku=f"T-{next(_sku_counter):06d}-{self.shop_id.hex[:6]}",
            rent_price=Decimal(rent_price),
            color=color,
            size=size,
            quantity=quantity,
            status=status,
            is_available=is_available,
            created_at=(
                datetime.combine(created_on, time(10), BUSINESS_TIME_ZONE) if created_on else None
            ),
        )
        return product_id, variation_id

    def book(
        self,
        product_variation: tuple[uuid.UUID, uuid.UUID],
        from_date: date,
        to_date: date,
        *,
        quantity: int = 1,
        status: str = "confirmed",
        outlet: str | None = None,
    ) -> tuple[str, uuid.UUID]:
        """One order with one line. Returns (booking_number, booking_item_id)."""
        product_id, variation_id = product_variation
        if self.customer_id is None:
            self.customer_id = writer.insert_customer(
                self.conn,
                shop_id=self.shop_id,
                first_name="Test",
                last_name="Customer",
                phone=f"+91-00000-{self.shop_id.hex[:5]}",
            )
        number = f"TB-{next(_booking_counter):06d}-{self.shop_id.hex[:6]}"
        booking_id = writer.insert_booking(
            self.conn,
            shop_id=self.shop_id,
            customer_id=self.customer_id,
            booking_number=number,
            status="cancelled" if status == "cancelled" else "confirmed",
        )
        outlet_id = self.outlets[outlet] if outlet else next(iter(self.outlets.values()))
        item_id = writer.insert_booking_item(
            self.conn,
            shop_id=self.shop_id,
            booking_id=booking_id,
            product_id=product_id,
            variation_id=variation_id,
            outlet_id=outlet_id,
            from_date=from_date,
            to_date=to_date,
            rent_amount=Decimal("1000"),
            quantity=quantity,
            status=status,
        )
        return number, item_id

    def maintenance(
        self,
        variation_id: uuid.UUID,
        *,
        task_type: str = "maintenance",
        status: str = "pending",
        booking_item_id: uuid.UUID | None = None,
    ) -> None:
        writer.insert_maintenance_task(
            self.conn,
            shop_id=self.shop_id,
            variation_id=variation_id,
            task_type=task_type,
            status=status,
            booking_item_id=booking_item_id,
        )


def make_world(
    conn: psycopg.Connection,
    outlets: dict[str, str] | None = None,
    shop_name: str = "Test Bridal",
) -> World:
    """A new shop with branches {code: name}; default two branches BR1, BR2."""
    outlets = outlets or {"BR1": "MG Road, Kochi", "BR2": "Edappally, Kochi"}
    shop_id = writer.insert_shop(conn, name=shop_name)
    outlet_ids = {
        code: writer.insert_outlet(conn, shop_id=shop_id, name=name, code=code)
        for code, name in outlets.items()
    }
    return World(conn=conn, shop_id=shop_id, outlets=outlet_ids)
