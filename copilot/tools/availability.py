"""check_availability: which items are free for a date range."""

from __future__ import annotations

from collections import defaultdict
from uuid import UUID

from copilot.context import TenantContext
from copilot.db import ReadOnlyDB
from copilot.tools._scope import category_names, resolve_branch, search_terms
from copilot.tools.capacity import (
    BLOCKING_STATUSES,
    BookingLine,
    VariationState,
    capacity_reason,
    compute_capacity,
    free_units,
)
from copilot.tools.inventory import ITEM_SELECT
from copilot.tools.schemas import (
    AvailabilityItem,
    CheckAvailabilityInput,
    CheckAvailabilityOutput,
)

#: Upper bound on items evaluated per question; a vague query ("dress") over a
#: large catalogue is cut off and flagged `truncated` rather than slow.
MAX_ITEMS = 60
#: Items returned to the model (available ones first).
MAX_RETURNED = 25

# Units in open repair/cleaning per item: port of `getMaintenanceBlockedQuantity`.
# A task raised from a return counts that booking line's quantity, a manual
# task counts one unit.
_REPAIR_SQL = """
    SELECT mt.variation_id, sum(coalesce(bi.quantity, 1))::int AS units
    FROM copilot.maintenance_tasks mt
    LEFT JOIN copilot.booking_items bi ON bi.id = mt.booking_id
    WHERE mt.status IN ('pending', 'in_progress') AND mt.variation_id = ANY(%(ids)s)
    GROUP BY mt.variation_id
"""

# Blocking booking lines overlapping the window, with their whole date range.
_LINES_SQL = """
    SELECT bi.variation_id, b.booking_number, bi.from_date, bi.to_date, bi.quantity
    FROM copilot.booking_items bi
    JOIN copilot.bookings b ON b.id = bi.booking_id
    WHERE bi.variation_id = ANY(%(ids)s)
      AND bi.status::text = ANY(%(blocking)s)
      AND bi.from_date <= %(to)s AND bi.to_date >= %(from)s
    ORDER BY bi.from_date, b.booking_number
"""


async def check_availability(
    db: ReadOnlyDB, ctx: TenantContext, inp: CheckAvailabilityInput
) -> CheckAvailabilityOutput:
    """Check which items are free to rent for a date range, item by item.

    Use for "is X free on <date>", "which bridal sets are available from 18
    to 20 Dec at Branch 2", "can we give 2 jewellery sets on the 20th".
    item_or_category can be a product name, category, colour or SKU. Dates
    are inclusive (pickup day to return day). For each matching item it says
    whether `quantity` units are free on every day, how many units are free,
    and if not, Rentque's reason (already booked, in repair, withdrawn...) with
    the competing booking numbers. Retired items are not listed.
    """
    async with db.scoped(ctx) as conn:
        branch = await resolve_branch(conn, ctx, inp.branch)
        cursor = await conn.execute(
            ITEM_SELECT + " AND v.status <> 'retired' ORDER BY p.name, v.sku LIMIT %(limit)s",
            {
                "outlet_id": branch.outlet_id,
                "terms": search_terms(inp.item_or_category),
                "limit": MAX_ITEMS,
            },
        )
        items = await cursor.fetchall()
        if not items:
            return _empty(inp, branch.label, await category_names(conn))

        ids = [row["id"] for row in items]
        cursor = await conn.execute(_REPAIR_SQL, {"ids": ids})
        repair = {row["variation_id"]: row["units"] for row in await cursor.fetchall()}
        cursor = await conn.execute(
            _LINES_SQL,
            {
                "ids": ids,
                "blocking": list(BLOCKING_STATUSES),
                "from": inp.date_from,
                "to": inp.date_to,
            },
        )
        lines: dict[UUID, list[BookingLine]] = defaultdict(list)
        for row in await cursor.fetchall():
            lines[row["variation_id"]].append(
                BookingLine(
                    row["booking_number"], row["from_date"], row["to_date"], row["quantity"]
                )
            )

    results: list[AvailabilityItem] = []
    for row in items:
        state = VariationState(
            status=row["status"],
            is_available=row["is_available"],
            quantity=row["quantity"],
            blocked_for_repair=repair.get(row["id"], 0),
        )
        outcome = compute_capacity(
            state, inp.date_from, inp.date_to, inp.quantity, lines.get(row["id"], [])
        )
        results.append(
            AvailabilityItem(
                sku=row["sku"],
                product=row["product"],
                category=row["category"],
                color=row["color"],
                size=row["size"],
                branch=row["branch"],
                rent_price=row["rent_price"],
                available=outcome.fits,
                free_units=free_units(outcome, inp.quantity),
                total_units=row["quantity"],
                units_in_repair=state.blocked_for_repair,
                reason=None if outcome.fits else capacity_reason(outcome, inp.quantity),
                conflicting_bookings=list(outcome.conflicting_booking_numbers),
            )
        )

    results.sort(key=lambda item: not item.available)  # stable: keeps name order
    total = items[0]["total"]
    return CheckAvailabilityOutput(
        item_or_category=inp.item_or_category,
        date_from=inp.date_from,
        date_to=inp.date_to,
        branch=branch.label,
        quantity=inp.quantity,
        matched_items=total,
        evaluated_items=len(results),
        available_items=sum(item.available for item in results),
        items=results[:MAX_RETURNED],
        truncated=total > MAX_RETURNED,
    )


def _empty(
    inp: CheckAvailabilityInput, branch: str, suggestions: list[str]
) -> CheckAvailabilityOutput:
    return CheckAvailabilityOutput(
        item_or_category=inp.item_or_category,
        date_from=inp.date_from,
        date_to=inp.date_to,
        branch=branch,
        quantity=inp.quantity,
        matched_items=0,
        evaluated_items=0,
        available_items=0,
        items=[],
        truncated=False,
        category_suggestions=suggestions,
    )
