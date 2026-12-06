"""get_dead_stock: items nobody has rented recently."""

from __future__ import annotations

from datetime import date, timedelta

from copilot.config import business_today
from copilot.context import TenantContext
from copilot.db import ReadOnlyDB
from copilot.tools._scope import MATCH_ALL_TERMS, resolve_branch, search_terms
from copilot.tools.schemas import DeadStockItem, GetDeadStockInput, GetDeadStockOutput

#: Booking-line statuses that mean the item really went (or is going) out to a
#: customer. `draft` and `cancelled` never left the shelf.
RENTAL_STATUSES = ("confirmed", "pickup_pending", "rented", "return_pending", "returned", "overdue")

# Per item: the last day it was with a customer up to today, whether any of
# those days fall in the window, and whether a future rental is booked.
# `rented`/`overdue` lines are still physically out, so they count up to today
# even past their return date.
_DEAD_STOCK_SQL = (
    """
    WITH rentals AS (
        SELECT bi.variation_id,
               max(CASE WHEN bi.status IN ('rented', 'overdue') THEN %(today)s::date
                        ELSE least(bi.to_date, %(today)s::date) END)
                   FILTER (WHERE bi.from_date <= %(today)s) AS last_rented_on,
               bool_or(bi.from_date > %(today)s) AS has_upcoming
        FROM copilot.booking_items bi
        WHERE bi.status::text = ANY(%(rental_statuses)s)
        GROUP BY bi.variation_id
    )
    SELECT v.sku, p.name AS product, c.name AS category, o.name AS branch, v.rent_price,
           v.status::text AS status, r.last_rented_on,
           coalesce(r.has_upcoming, false) AS has_upcoming,
           %(today)s::date - coalesce(r.last_rented_on, v.created_at::date) AS days_idle,
           count(*) OVER () AS total
    FROM copilot.product_variations v
    JOIN copilot.products p ON p.id = v.product_id
    JOIN copilot.categories c ON c.id = p.category_id
    LEFT JOIN copilot.outlets o ON o.id = v.outlet_id
    LEFT JOIN rentals r ON r.variation_id = v.id
    WHERE p.is_active
      AND v.status <> 'retired'
      AND v.created_at::date <= %(cutoff)s
      AND (r.last_rented_on IS NULL OR r.last_rented_on <= %(cutoff)s)
      AND (%(outlet_id)s::uuid IS NULL OR v.outlet_id = %(outlet_id)s::uuid)
      AND """
    + MATCH_ALL_TERMS
    + """
    ORDER BY days_idle DESC, p.name, v.sku
    LIMIT %(limit)s
    """
)


async def get_dead_stock(
    db: ReadOnlyDB, ctx: TenantContext, inp: GetDeadStockInput, today: date | None = None
) -> GetDeadStockOutput:
    """List items that have not been rented in the last `days` days ("dead stock").

    Use for "show dead stock", "what hasn't moved in 60 days", "slow items at
    Branch 3". An item is dead when it was not out with a customer on any of the
    last `days` days (today included). Items added more recently than that, and
    retired items, are excluded. Each item shows when it was last rented, days
    idle, and whether a future booking already exists. Longest idle first.
    """
    today = today or business_today()
    # The window is the last `days` days including today; an item idle since
    # `cutoff` or earlier has had zero rental days in it.
    cutoff = today - timedelta(days=inp.days)

    async with db.scoped(ctx) as conn:
        branch = await resolve_branch(conn, ctx, inp.branch)
        cursor = await conn.execute(
            _DEAD_STOCK_SQL,
            {
                "today": today,
                "cutoff": cutoff,
                "rental_statuses": list(RENTAL_STATUSES),
                "outlet_id": branch.outlet_id,
                "terms": search_terms(inp.category or ""),
                "limit": inp.limit,
            },
        )
        rows = await cursor.fetchall()

    total = rows[0]["total"] if rows else 0
    return GetDeadStockOutput(
        days=inp.days,
        as_of=today,
        branch=branch.label,
        total_dead_items=total,
        items=[
            DeadStockItem(
                sku=r["sku"],
                product=r["product"],
                category=r["category"],
                branch=r["branch"],
                rent_price=r["rent_price"],
                status=r["status"],
                last_rented_on=r["last_rented_on"],
                days_idle=r["days_idle"],
                has_upcoming_booking=r["has_upcoming"],
            )
            for r in rows
        ],
        truncated=total > len(rows),
    )
