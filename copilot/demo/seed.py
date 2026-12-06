"""Seed a FAKE demo business, "Demo Bridal Rentals", into a local demo/test database.

    python -m copilot.demo.seed --target demo      # after setup_db

Everything is invented: names come from small hard-coded lists, phone numbers
are +91-00000-NNNNN (not dialable), emails use the reserved `.invalid` TLD.
The output is fully deterministic (fixed RNG seed, ids from uuid5, dates
relative to a pinned "today"), so the evals can assert exact facts.

Besides ~200 random items and ~500 random orders, it plants ANCHORS: named
items in known states (booked on 20 Dec, in repair, retired, idle for 100
days...) that evals/questions.yaml asks about. Random orders never touch
anchors, so their facts stay stable however the random part changes.
"""

from __future__ import annotations

import argparse
import os
import random
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

import psycopg

from copilot.config import BUSINESS_TIME_ZONE as IST
from copilot.context import Role
from copilot.demo import writer
from copilot.demo.identities import (
    DEMO_OUTLETS,
    DEMO_SHOP_ID,
    DEMO_SHOP_NAME,
    OTHER_SHOP_ID,
    OTHER_SHOP_NAME,
    demo_id,
    outlet_id,
    user_id,
)
from copilot.demo.setup_db import assert_local_database

RNG_SEED = 20261205
DEFAULT_TODAY = date(2026, 12, 5)
N_ITEMS = 200
N_ORDERS = 500
#: Booking history starts this many days before "today" (and runs ~75 days ahead).
HISTORY_DAYS = 210
#: Share of items given one early rental, so "never rented" stays the exception.
BACKFILL_SHARE = 0.75

# --- catalogue templates --------------------------------------------------------
# category -> (product styles, rent range in ₹, sizes, units per item range)
CATALOGUE: dict[str, tuple[list[str], tuple[int, int], list[str], tuple[int, int]]] = {
    "Bridal Lehenga": (
        ["Royal", "Zardozi", "Heritage", "Mirror Work", "Velvet", "Banarasi", "Floral", "Kalidar"],
        (8000, 35000), ["S", "M", "L", "XL"], (1, 1),
    ),
    "Bridal Saree": (
        ["Kanjeevaram", "Kasavu", "Banarasi", "Organza", "Tissue", "Silk"],
        (5000, 25000), ["Free size"], (1, 1),
    ),
    "Bridal Jewellery Set": (
        ["Kundan", "Temple", "Polki", "Antique Gold", "Pearl", "Palakka"],
        (3000, 15000), ["Free size"], (1, 4),
    ),
    "Christian Wedding Gown": (
        ["Lace", "Cathedral Train", "Satin", "Princess", "Off-shoulder"],
        (6000, 25000), ["S", "M", "L", "XL"], (1, 1),
    ),
    "Reception Gown": (
        ["Ball", "Mermaid", "A-line", "Sequin", "Trail"],
        (5000, 20000), ["S", "M", "L", "XL"], (1, 1),
    ),
    "Nikah Kaftan": (
        ["Embroidered", "Pearl Work", "Chiffon", "Stone Work"],
        (4000, 15000), ["S", "M", "L", "XL"], (1, 1),
    ),
    "Groom Sherwani": (
        ["Silk", "Jodhpuri", "Indo-Western", "Brocade", "Velvet"],
        (4000, 15000), ["38", "40", "42", "44"], (1, 1),
    ),
    "Kids Ethnic Wear": (
        ["Pattu Pavada", "Mini Lehenga", "Kurta Set", "Flower Girl"],
        (1000, 4000), ["4-6Y", "6-8Y", "8-10Y"], (1, 2),
    ),
    "Accessories": (
        ["Bridal Dupatta", "Safa Turban", "Embroidered Mojari", "Bridal Clutch"],
        (500, 2500), ["Free size"], (2, 6),
    ),
}  # fmt: skip
COLOURS = ["Maroon", "Red", "Ivory", "Gold", "Emerald", "Navy", "Pink", "Peach", "Mint", "Wine",
           "Royal Blue", "Champagne", "Lavender", "Teal"]  # fmt: skip
# Flagship branch carries more stock.
BRANCH_WEIGHTS = {"BR1": 0.32, "BR2": 0.26, "BR3": 0.22, "BR4": 0.20}
# Kerala wedding season peaks Nov-Feb and Apr-May.
MONTH_WEIGHT = {1: 1.5, 2: 1.2, 3: 0.6, 4: 1.0, 5: 1.1, 6: 0.4, 7: 0.4, 8: 0.8, 9: 0.9,
                10: 1.3, 11: 1.9, 12: 2.2}  # fmt: skip

FIRST_NAMES = ["Anjali", "Fathima", "Aysha", "Merin", "Sneha", "Nimisha", "Shabna", "Ann Mary",
               "Devika", "Hiba", "Riya", "Neethu", "Gopika", "Safa", "Teresa", "Lakshmi",
               "Nasrin", "Aparna", "Diya", "Swathi", "Rinsha", "Jismi", "Athira", "Sana",
               "Meera"]  # fmt: skip
LAST_NAMES = ["Nair", "Menon", "Thomas", "Joseph", "Kurian", "Rahman", "Basheer", "Pillai",
              "Varghese", "Krishnan", "Abraham", "Haneefa", "Mathew", "Warrier", "Ali", "George",
              "Panicker", "Kutty", "Iqbal", "Chacko"]  # fmt: skip

# Lines that hold stock (Rentque BLOCKING_STATUSES); used to avoid overbooking.
_HOLDS_STOCK = {"draft", "confirmed", "pickup_pending", "rented", "return_pending", "overdue"}


@dataclass
class Item:
    product_id: UUID
    variation_id: UUID
    outlet: str
    category: str
    name: str
    rent: Decimal
    units: int
    popularity: float
    created: date
    anchor: bool = False
    #: No rentals after this date (makes realistic dead stock).
    cold_after: date | None = None
    usage: dict[date, int] = field(default_factory=lambda: defaultdict(int))

    def fits(self, start: date, end: date, qty: int) -> bool:
        return all(self.usage[d] + qty <= self.units for d in _days(start, end))

    def hold(self, start: date, end: date, qty: int) -> None:
        for d in _days(start, end):
            self.usage[d] += qty


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def _at(day: date, hour: int = 11) -> datetime:
    return datetime.combine(day, time(hour), IST)


def _money(value: float) -> Decimal:
    return Decimal(round(value / 100.0) * 100)


class Seeder:
    def __init__(self, conn: psycopg.Connection, today: date) -> None:
        self.conn = conn
        self.today = today
        self.rng = random.Random(RNG_SEED)
        self.items: list[Item] = []
        self.categories: dict[str, UUID] = {}
        self.customers: list[UUID] = []
        self.order_seq = 0
        self.anchor_names: set[str] = set()
        self.sku_seq: dict[str, int] = defaultdict(int)

    # --- structure ------------------------------------------------------------
    def shop(self) -> None:
        writer.insert_shop(self.conn, name=DEMO_SHOP_NAME, id=DEMO_SHOP_ID)
        writer.insert_user(
            self.conn, shop_id=DEMO_SHOP_ID, role=Role.ADMIN.value, first_name="Demo",
            last_name="Owner", email="owner@demo-bridal.invalid", id=user_id(Role.ADMIN),
        )  # fmt: skip
        for n, (code, name) in enumerate(DEMO_OUTLETS.items(), start=1):
            oid = writer.insert_outlet(
                self.conn, shop_id=DEMO_SHOP_ID, name=name, code=code, id=outlet_id(code)
            )
            for role in (Role.MANAGER, Role.STAFF):
                writer.insert_user(
                    self.conn, shop_id=DEMO_SHOP_ID, role=role.value, outlet_id=oid,
                    first_name=f"Demo {role.value.title()}", last_name=f"Branch {n}",
                    email=f"{role.value}{n}@demo-bridal.invalid", id=user_id(role, n),
                )  # fmt: skip
        for category in CATALOGUE:
            self.categories[category] = writer.insert_category(
                self.conn, shop_id=DEMO_SHOP_ID, name=category, id=demo_id(f"cat:{category}")
            )

    def customers_(self, count: int = 260) -> None:
        for i in range(count):
            self.customers.append(
                writer.insert_customer(
                    self.conn, shop_id=DEMO_SHOP_ID, first_name=self.rng.choice(FIRST_NAMES),
                    last_name=self.rng.choice(LAST_NAMES), phone=f"+91-00000-{i:05d}",
                    email=f"customer{i}@example.invalid" if i % 3 == 0 else None,
                    id=demo_id(f"customer:{i}"),
                )
            )  # fmt: skip

    # --- items -------------------------------------------------------------------
    def add_item(
        self,
        *,
        name: str,
        category: str,
        outlet: str,
        rent: int,
        colour: str,
        size: str,
        units: int = 1,
        status: str = "available",
        is_available: bool = True,
        created: date | None = None,
        anchor: bool = False,
        popularity: float = 1.0,
        cold_after: date | None = None,
    ) -> Item:
        key = f"item:{len(self.items)}:{name}:{outlet}"
        product_id = writer.insert_product(
            self.conn, shop_id=DEMO_SHOP_ID, category_id=self.categories[category], name=name,
            id=demo_id(f"product:{key}"),
        )  # fmt: skip
        prefix = "".join(w[0] for w in category.split()).upper()
        self.sku_seq[prefix] += 1
        # Owned since just before the booking history starts, so idle times
        # never exceed what the history can show.
        created = created or self.today - timedelta(
            days=self.rng.randint(HISTORY_DAYS + 5, HISTORY_DAYS + 60)
        )
        variation_id = writer.insert_variation(
            self.conn, product_id=product_id, outlet_id=outlet_id(outlet),
            sku=f"DBR-{prefix}-{self.sku_seq[prefix]:03d}", rent_price=Decimal(rent),
            buying_price=Decimal(rent * self.rng.randint(4, 7)), color=colour, size=size,
            quantity=units, status=status, is_available=is_available, created_at=_at(created),
            id=demo_id(f"variation:{key}"),
        )  # fmt: skip
        item = Item(product_id, variation_id, outlet, category, name, Decimal(rent), units,
                    popularity, created, anchor, cold_after)  # fmt: skip
        if status == "maintenance":  # Rentque sets this status when a repair task opens
            writer.insert_maintenance_task(
                self.conn, shop_id=DEMO_SHOP_ID, variation_id=variation_id,
                outlet_id=outlet_id(outlet),
            )  # fmt: skip
        self.items.append(item)
        return item

    def anchors(self) -> dict[str, Item]:
        """Items in known states that the evals ask about. Never randomly booked."""
        long_ago = self.today - timedelta(days=HISTORY_DAYS + 30)
        a = {
            "royal_maroon": self.add_item(name="Royal Maroon Bridal Lehenga",
                category="Bridal Lehenga", outlet="BR2", rent=28000, colour="Maroon", size="M",
                created=long_ago, anchor=True),
            "peach_floral": self.add_item(name="Peach Floral Bridal Lehenga",
                category="Bridal Lehenga", outlet="BR2", rent=18000, colour="Peach", size="S",
                created=long_ago, anchor=True),
            "kundan_set": self.add_item(name="Kundan Bridal Jewellery Set",
                category="Bridal Jewellery Set", outlet="BR2", rent=9000, colour="Gold",
                size="Free size", units=3, created=long_ago, anchor=True),
            "temple_set": self.add_item(name="Temple Bridal Jewellery Set",
                category="Bridal Jewellery Set", outlet="BR2", rent=7500, colour="Gold",
                size="Free size", units=2, created=long_ago, anchor=True),
            "ivory_gown": self.add_item(name="Ivory Pearl Reception Gown",
                category="Reception Gown", outlet="BR1", rent=16000, colour="Ivory", size="M",
                created=long_ago, anchor=True),
            "emerald_sherwani": self.add_item(name="Emerald Silk Sherwani",
                category="Groom Sherwani", outlet="BR3", rent=9000, colour="Emerald", size="40",
                status="retired", created=long_ago, anchor=True),
            "navy_sherwani": self.add_item(name="Navy Velvet Sherwani",
                category="Groom Sherwani", outlet="BR4", rent=11000, colour="Navy", size="42",
                is_available=False, created=long_ago, anchor=True),
            "vintage_saree": self.add_item(name="Vintage Gold Kanjeevaram Saree",
                category="Bridal Saree", outlet="BR1", rent=14000, colour="Gold",
                size="Free size", created=long_ago, anchor=True),
            "champagne_gown": self.add_item(name="Champagne Trail Gown",
                category="Reception Gown", outlet="BR3", rent=12000, colour="Champagne",
                size="L", created=long_ago, anchor=True),
            "red_banarasi": self.add_item(name="Red Banarasi Bridal Lehenga",
                category="Bridal Lehenga", outlet="BR1", rent=24000, colour="Red", size="L",
                status="in_transfer", created=long_ago, anchor=True),
        }  # fmt: skip
        self.anchor_names = {item.name for item in a.values()}
        return a

    def random_items(self, count: int) -> None:
        recent_cutoff = self.today - timedelta(days=45)
        for i in range(count):
            category = self.rng.choices(list(CATALOGUE), weights=[22, 14, 12, 8, 9, 6, 11, 8, 10])[
                0
            ]
            styles, (lo, hi), sizes, (u_lo, u_hi) = CATALOGUE[category]
            colour = self.rng.choice(COLOURS)
            style = self.rng.choice(styles)
            noun = {"Bridal Jewellery Set": "", "Accessories": "", "Kids Ethnic Wear": ""}.get(
                category, category.replace("Christian Wedding ", "Wedding ")
            )
            name = " ".join(part for part in (colour, style, noun) if part)
            while name in self.anchor_names:  # keep anchor names unique for the evals
                colour = self.rng.choice(COLOURS)
                name = " ".join(part for part in (colour, style, noun) if part)
            created = (
                recent_cutoff + timedelta(days=self.rng.randint(0, 40)) if i % 14 == 0 else None
            )
            # About one item in six goes cold: no rentals in the last 70-200 days.
            cold = (
                self.today - timedelta(days=self.rng.randint(70, 200))
                if self.rng.random() < 0.17
                else None
            )
            outlet = self.rng.choices(list(BRANCH_WEIGHTS), weights=list(BRANCH_WEIGHTS.values()))[
                0
            ]
            status = "maintenance" if self.rng.random() < 0.02 else "available"
            self.add_item(
                name=name, category=category, outlet=outlet,
                rent=int(_money(self.rng.uniform(lo, hi))), colour=colour,
                size=self.rng.choice(sizes), units=self.rng.randint(u_lo, u_hi), status=status,
                created=created, popularity=self.rng.lognormvariate(0, 0.6), cold_after=cold,
            )  # fmt: skip

    # --- orders ------------------------------------------------------------------
    def _status_for(self, start: date, end: date) -> str:
        r = self.rng.random()
        if end < self.today:
            if end >= self.today - timedelta(days=6) and r < 0.12:
                return "overdue"
            return "cancelled" if r > 0.93 else "returned"
        if start <= self.today:
            return "pickup_pending" if start == self.today and r < 0.5 else "rented"
        return "draft" if r < 0.05 else "cancelled" if r > 0.90 else "confirmed"

    def _random_start(self) -> date:
        window_start = self.today - timedelta(days=HISTORY_DAYS)
        days = [window_start + timedelta(days=i) for i in range(HISTORY_DAYS + 75)]
        weights = [MONTH_WEIGHT[d.month] for d in days]
        return self.rng.choices(days, weights=weights)[0]

    def order(
        self,
        lines: list[tuple[Item, date, date, int]],
        status: str | None = None,
        customer: UUID | None = None,
    ) -> str:
        """Insert one order with its lines and payments; returns the booking number."""
        self.order_seq += 1
        number = f"DBR-2026-{self.order_seq:04d}"
        start = min(s for _, s, _, _ in lines)
        end = max(e for _, _, e, _ in lines)
        line_status = status or self._status_for(start, end)
        outlet = lines[0][0].outlet
        staff = user_id(self.rng.choice([Role.MANAGER, Role.STAFF]), int(outlet[2:]))
        created = start - timedelta(days=self.rng.randint(3, 45))

        gross = sum(item.rent * qty for item, _, _, qty in lines)
        discount = _money(float(gross) * self.rng.choice([0, 0, 0, 0.05, 0.1]))
        total = gross - discount if line_status != "cancelled" else Decimal(0)
        deposit = _money(float(gross) * 0.2)
        order_status = {"cancelled": "cancelled", "draft": "draft"}.get(line_status, "confirmed")
        paid_in_full = line_status in {"returned", "rented", "overdue", "return_pending"}
        advance = _money(float(total) * self.rng.choice([0.3, 0.4, 0.5]))
        payment_status = (
            "paid" if paid_in_full else "partial" if line_status == "confirmed" else "unpaid"
        )
        booking_id = writer.insert_booking(
            self.conn, shop_id=DEMO_SHOP_ID,
            customer_id=customer or self.rng.choice(self.customers), booking_number=number,
            status=order_status, total_amount=total,
            security_deposit=deposit, payment_status=payment_status, created_at=_at(created),
            handled_by_id=staff, id=demo_id(f"booking:{number}"),
        )  # fmt: skip
        for n, (item, s, e, qty) in enumerate(lines):
            writer.insert_booking_item(
                self.conn, shop_id=DEMO_SHOP_ID, booking_id=booking_id,
                product_id=item.product_id, variation_id=item.variation_id,
                outlet_id=outlet_id(item.outlet), from_date=s, to_date=e, rent_amount=item.rent,
                quantity=qty, status=line_status, id=demo_id(f"line:{number}:{n}"),
            )  # fmt: skip
            if line_status in _HOLDS_STOCK:
                item.hold(s, e, qty)
        self._payments(booking_id, outlet, staff, line_status, total, advance, created, start)
        return number

    def _payments(
        self,
        booking_id: UUID,
        outlet: str,
        staff: UUID,
        status: str,
        total: Decimal,
        advance: Decimal,
        created: date,
        start: date,
    ) -> None:
        if status in {"cancelled", "draft"} or total <= 0:
            return
        method = self.rng.choice(["upi", "upi", "cash", "card", "bank_transfer"])

        def pay(amount: Decimal, kind: str, day: date) -> None:
            writer.insert_payment(
                self.conn, shop_id=DEMO_SHOP_ID, outlet_id=outlet_id(outlet),
                booking_id=booking_id, amount=amount, payment_type=kind, payment_method=method,
                created_at=_at(min(day, self.today), 12), recorded_by_id=staff,
            )  # fmt: skip

        if advance > 0:
            pay(advance, "advance", created)
        if status != "confirmed" and total - advance > 0:
            pay(total - advance, "balance", start)

    def backfill_history(self) -> None:
        """Give most items one early, returned rental, as a real shop's history would.

        Without it, an unpopular item's only evidence is "no rentals at all",
        which the dead-stock report would show as "never rented" for months.
        """
        start = self.today - timedelta(days=HISTORY_DAYS)
        for item in self.items:
            if item.anchor or item.created >= start or self.rng.random() > BACKFILL_SHARE:
                continue
            latest = min(item.cold_after or self.today, self.today) - timedelta(days=75)
            span = (latest - start).days
            if span < 5:
                continue
            day = start + timedelta(days=self.rng.randint(0, span))
            end = day + timedelta(days=self.rng.choice([1, 2, 3]))
            if item.fits(day, end, 1):
                self.order([(item, day, end, 1)], "returned")

    def random_orders(self, count: int) -> None:
        candidates = [item for item in self.items if not item.anchor]
        by_outlet: dict[str, list[Item]] = defaultdict(list)
        for item in candidates:
            by_outlet[item.outlet].append(item)
        made = attempts = 0
        while made < count and attempts < count * 20:
            attempts += 1
            start = self._random_start()
            end = start + timedelta(days=self.rng.choice([1, 2, 2, 3, 3, 4]))
            outlet = self.rng.choices(list(BRANCH_WEIGHTS), weights=list(BRANCH_WEIGHTS.values()))[
                0
            ]
            pool = by_outlet[outlet]
            lines: list[tuple[Item, date, date, int]] = []
            for _ in range(self.rng.choices([1, 2, 3], weights=[45, 35, 20])[0]):
                item = self.rng.choices(pool, weights=[i.popularity for i in pool])[0]
                gone_cold = item.cold_after is not None and end > item.cold_after
                not_yet_owned = start <= item.created
                already_in_order = any(item is line[0] for line in lines)
                if gone_cold or not_yet_owned or already_in_order:
                    continue
                if item.fits(start, end, 1):
                    lines.append((item, start, end, 1))
            if lines:
                self.order(lines)
                made += 1

    def anchor_orders(self, a: dict[str, Item]) -> dict[str, str]:
        def d(day: int) -> date:
            return date(self.today.year, 12, day)

        def ago(days: int) -> date:
            return self.today - timedelta(days=days)

        customer = self.customers[0]
        numbers = {
            # Royal Maroon: fully booked across 20 Dec.
            "royal_maroon": self.order([(a["royal_maroon"], d(18), d(21), 1)], "confirmed",
                                       customer),
            # Kundan set: 2 of 3 units out on 19-20 Dec.
            "kundan_set": self.order([(a["kundan_set"], d(19), d(20), 2)], "confirmed", customer),
            # Peach Floral: a booking that ends the day before 20 Dec (still free on 20th).
            "peach_floral": self.order([(a["peach_floral"], d(15), d(19), 1)], "confirmed",
                                       customer),
            # Temple set: a cancelled booking over 20 Dec does not block.
            "temple_set": self.order([(a["temple_set"], d(19), d(21), 1)], "cancelled", customer),
            # Vintage saree: last rented 100 days ago, nothing since (dead stock).
            "vintage_saree": self.order([(a["vintage_saree"], ago(103), ago(100), 1)],
                                        "returned", customer),
        }  # fmt: skip
        writer.insert_maintenance_task(
            self.conn, shop_id=DEMO_SHOP_ID, variation_id=a["ivory_gown"].variation_id,
            task_type="maintenance", status="pending", outlet_id=outlet_id("BR1"),
        )  # fmt: skip
        return numbers

    def other_tenant(self) -> None:
        """A second business with look-alike items, to prove tenant isolation in demos."""
        writer.insert_shop(self.conn, name=OTHER_SHOP_NAME, id=OTHER_SHOP_ID)
        oid = writer.insert_outlet(
            self.conn, shop_id=OTHER_SHOP_ID, name="Main Road", code="BR1",
            id=outlet_id("BR1", shop="other"),
        )  # fmt: skip
        cat = writer.insert_category(
            self.conn, shop_id=OTHER_SHOP_ID, name="Bridal Lehenga", id=demo_id("cat:other")
        )
        cust = writer.insert_customer(
            self.conn, shop_id=OTHER_SHOP_ID, first_name="Other", last_name="Customer",
            phone="+91-00000-99999", id=demo_id("customer:other"),
        )  # fmt: skip
        for i in range(6):
            pid = writer.insert_product(
                self.conn, shop_id=OTHER_SHOP_ID, category_id=cat,
                name="Royal Maroon Bridal Lehenga" if i == 0 else f"Other Lehenga {i}",
                id=demo_id(f"other:product:{i}"),
            )  # fmt: skip
            vid = writer.insert_variation(
                self.conn, product_id=pid, outlet_id=oid, sku=f"OTR-{i:03d}",
                rent_price=Decimal(5000), quantity=1, id=demo_id(f"other:variation:{i}"),
            )  # fmt: skip
            bid = writer.insert_booking(
                self.conn, shop_id=OTHER_SHOP_ID, customer_id=cust,
                booking_number=f"OTR-2026-{i:04d}", id=demo_id(f"other:booking:{i}"),
            )  # fmt: skip
            writer.insert_booking_item(
                self.conn, shop_id=OTHER_SHOP_ID, booking_id=bid, product_id=pid,
                variation_id=vid, outlet_id=oid, from_date=date(self.today.year, 12, 20),
                to_date=date(self.today.year, 12, 20), rent_amount=Decimal(5000),
            )  # fmt: skip


def seed(conn: psycopg.Connection, today: date = DEFAULT_TODAY) -> dict[str, str]:
    """Insert the whole demo dataset in one transaction. Returns anchor booking numbers."""
    with conn.transaction():
        s = Seeder(conn, today)
        s.shop()
        s.customers_()
        anchors = s.anchors()
        s.random_items(N_ITEMS - len(anchors))
        numbers = s.anchor_orders(anchors)
        s.backfill_history()
        s.random_orders(N_ORDERS - s.order_seq)
        s.other_tenant()
    # Fresh statistics after a bulk load, so the planner sees ~800 booking
    # lines rather than the empty tables it last analyzed.
    for table in ("products", "product_variations", "bookings", "booking_items",
                  "maintenance_tasks", "outlets", "categories"):  # fmt: skip
        conn.execute(f"ANALYZE {table}")
    return numbers


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=["demo", "test"], default="demo")
    args = parser.parse_args()
    url = os.environ[f"{args.target.upper()}_ADMIN_DATABASE_URL"]
    dbname = assert_local_database(url)
    today = date.fromisoformat(os.environ.get("COPILOT_TODAY") or DEFAULT_TODAY.isoformat())
    with psycopg.connect(url) as conn:
        exists = conn.execute("SELECT 1 FROM shops WHERE id = %s", (DEMO_SHOP_ID,)).fetchone()
        if exists:
            raise SystemExit(f"{dbname} is already seeded; rerun setup_db first to reset it.")
        numbers = seed(conn, today)
        counts = conn.execute(
            "SELECT (SELECT count(*) FROM outlets WHERE shop_id = %(s)s) AS branches, "
            "(SELECT count(*) FROM product_variations v JOIN products p ON p.id = v.product_id "
            " WHERE p.shop_id = %(s)s) AS items, "
            "(SELECT count(*) FROM bookings WHERE shop_id = %(s)s) AS orders, "
            "(SELECT count(*) FROM booking_items WHERE shop_id = %(s)s) AS lines",
            {"s": DEMO_SHOP_ID},
        ).fetchone()
    print(f"Seeded {DEMO_SHOP_NAME} into {dbname} (today={today}): {counts}")
    print(f"Anchor bookings: {numbers}")


if __name__ == "__main__":
    main()
