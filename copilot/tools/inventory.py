"""search_inventory: find items in the catalogue."""

from __future__ import annotations

from typing import LiteralString

from copilot.context import TenantContext
from copilot.db import ReadOnlyDB
from copilot.tools._scope import MATCH_ALL_TERMS, category_names, resolve_branch, search_terms
from copilot.tools.schemas import InventoryItem, SearchInventoryInput, SearchInventoryOutput

#: Physical items the caller may see, joined to catalogue and branch names.
#: Callers append filters; `%(outlet_id)s` NULL means every visible branch.
ITEM_SELECT: LiteralString = (
    """
    SELECT v.id, v.sku, p.name AS product, c.name AS category, v.color, v.size,
           o.name AS branch, v.rent_price, v.quantity, v.status::text AS status,
           v.is_available, v.product_id, count(*) OVER () AS total
    FROM copilot.product_variations v
    JOIN copilot.products p ON p.id = v.product_id
    JOIN copilot.categories c ON c.id = p.category_id
    LEFT JOIN copilot.outlets o ON o.id = v.outlet_id
    WHERE p.is_active
      AND (%(outlet_id)s::uuid IS NULL OR v.outlet_id = %(outlet_id)s::uuid)
      AND """
    + MATCH_ALL_TERMS
)


async def search_inventory(
    db: ReadOnlyDB, ctx: TenantContext, inp: SearchInventoryInput
) -> SearchInventoryOutput:
    """Search the shop's rental items by name, category, colour, size or SKU.

    Use for "do we have...", "how many ... do we own", "what's the rent of ...",
    or to find an item before asking about it. Returns each physical item with
    its branch, rent price, units owned and current status. It does NOT say
    whether an item is free on given dates: use check_availability for that.
    """
    async with db.scoped(ctx) as conn:
        branch = await resolve_branch(conn, ctx, inp.branch)
        cursor = await conn.execute(
            ITEM_SELECT + " ORDER BY p.name, v.sku LIMIT %(limit)s",
            {"outlet_id": branch.outlet_id, "terms": search_terms(inp.query), "limit": inp.limit},
        )
        rows = await cursor.fetchall()
        suggestions = [] if rows else await category_names(conn)

    total = rows[0]["total"] if rows else 0
    return SearchInventoryOutput(
        query=inp.query,
        branch=branch.label,
        total_matched=total,
        items=[
            InventoryItem(
                sku=r["sku"],
                product=r["product"],
                category=r["category"],
                color=r["color"],
                size=r["size"],
                branch=r["branch"],
                rent_price=r["rent_price"],
                units=r["quantity"],
                status=r["status"],
                listed_for_rent=r["is_available"],
            )
            for r in rows
        ],
        truncated=total > len(rows),
        category_suggestions=suggestions,
    )
