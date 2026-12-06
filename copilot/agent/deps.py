"""Per-request dependencies, passed to nodes and tools through LangGraph's RunnableConfig.

Putting them in `config["configurable"]` (not in graph state or tool
arguments) is what keeps tenant scope out of the model's reach: the model
can only fill the fields of a tool's input schema, and none of those is a
shop, user or branch id.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from langchain_core.runnables import RunnableConfig

from copilot.context import TenantContext
from copilot.db import ReadOnlyDB

_KEY = "copilot_deps"


@dataclass(frozen=True)
class CopilotDeps:
    db: ReadOnlyDB
    ctx: TenantContext
    today: date
    #: Human-readable scope for the system prompt, e.g. "Edappally, Kochi (BR2) only".
    scope_label: str


def make_config(deps: CopilotDeps, thread_id: str, recursion_limit: int = 12) -> RunnableConfig:
    return {
        "configurable": {_KEY: deps, "thread_id": thread_id},
        "recursion_limit": recursion_limit,
    }


def deps_from_config(config: RunnableConfig) -> CopilotDeps:
    deps = (config.get("configurable") or {}).get(_KEY)
    if not isinstance(deps, CopilotDeps):
        # Fail closed: a run without a server-built context must not touch data.
        raise RuntimeError("No CopilotDeps in config; refusing to run without a tenant context")
    return deps


async def describe_scope(db: ReadOnlyDB, ctx: TenantContext) -> str:
    """'all branches' for owners, '<name> (<code>) only' for branch-scoped staff."""
    if ctx.outlet_scope is None:
        return "all branches"
    rows = await db.fetch_all(
        ctx,
        "SELECT name, code FROM copilot.outlets WHERE id = %s",
        (ctx.outlet_scope,),
    )
    if not rows:
        return "no branch (account not assigned to a branch)"
    return f"{rows[0]['name']} ({rows[0]['code']}) only"
