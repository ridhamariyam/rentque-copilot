"""Read-only, tenant-scoped database access.

Two independent layers keep a tool from ever seeing another tenant's rows:

1. Tool code filters by the `TenantContext` it is given.
2. The connection role (`copilot_ro`) cannot read Rentque's tables at all, only
   the views in the `copilot` schema (db/copilot_views.sql), which filter on
   `app.shop_id` / `app.outlet_id`. `scoped()` sets those per transaction with
   `set_config(..., is_local => true)`, so they disappear when the connection
   goes back to the pool. With no scope set, the views return nothing.

So even a tool that forgot its WHERE clause would get only the caller's data.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any, LiteralString

from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from copilot.context import TenantContext

Params = Mapping[str, Any] | Sequence[Any] | None


class ReadOnlyDB:
    """A connection pool whose every query runs inside a read-only, tenant-scoped transaction."""

    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    @classmethod
    async def connect(cls, url: str, *, max_size: int = 5) -> ReadOnlyDB:
        pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
            url,
            min_size=1,
            max_size=max_size,
            open=False,
            kwargs={"row_factory": dict_row, "options": "-c TimeZone=Asia/Kolkata"},
            connection_class=AsyncConnection[DictRow],
        )
        await pool.open(wait=True)
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def scoped(self, ctx: TenantContext) -> AsyncIterator[AsyncConnection[DictRow]]:
        """A connection inside a READ ONLY transaction scoped to `ctx`."""
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute("SET TRANSACTION READ ONLY")
            outlet = ctx.outlet_scope
            await conn.execute(
                "SELECT set_config('app.shop_id', %s, true), set_config('app.outlet_id', %s, true)",
                (str(ctx.shop_id), str(outlet) if outlet else ""),
            )
            yield conn

    async def fetch_all(
        self, ctx: TenantContext, query: LiteralString, params: Params = None
    ) -> list[DictRow]:
        """Run one query under `ctx`'s scope and return every row as a dict."""
        async with self.scoped(ctx) as conn:
            cursor = await conn.execute(query, params)
            return await cursor.fetchall()
