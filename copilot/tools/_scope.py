"""Shared helpers: turn what the user said ("Branch 2", "lehengas") into safe query filters."""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import DictRow

from copilot.context import TenantContext
from copilot.errors import AmbiguousError, ForbiddenError, NotFoundError


@dataclass(frozen=True)
class BranchScope:
    """The branch filter a tool must apply: one outlet, or None for the whole shop."""

    outlet_id: UUID | None
    label: str


_ALL_BRANCHES = "all branches"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _number(text: str) -> str | None:
    """The branch number in 'Branch 2', 'branch-02', '2' or code 'BR2'."""
    match = re.fullmatch(r"(?:branch|br|outlet|b)?\s*0*(\d+)", _norm(text))
    return match.group(1) if match else None


def match_outlets(requested: str, outlets: list[DictRow]) -> list[DictRow]:
    """Outlets matching a user's branch reference, best match tier only.

    Tiers: exact code/name, then branch number (against the digits in each
    code, e.g. 'Branch 2' -> BR2), then substring of the name.
    """
    wanted = _norm(requested)
    exact = [o for o in outlets if wanted in (_norm(o["code"]), _norm(o["name"]))]
    if exact:
        return exact
    number = _number(requested)
    if number is not None:
        by_number = [o for o in outlets if _number(o["code"]) == number]
        if by_number:
            return by_number
    return [o for o in outlets if wanted and wanted in _norm(o["name"])]


async def resolve_branch(
    conn: AsyncConnection[DictRow], ctx: TenantContext, requested: str | None
) -> BranchScope:
    """Resolve a branch reference and enforce the caller's branch permissions."""
    cursor = await conn.execute(
        "SELECT id, name, code FROM copilot.outlets WHERE is_active ORDER BY code"
    )
    outlets = await cursor.fetchall()
    by_id = {o["id"]: o for o in outlets}

    if not requested:
        scope = ctx.resolve_outlet(None)
        if scope is None:
            return BranchScope(None, _ALL_BRANCHES)
        own = by_id.get(scope)
        if own is None:
            raise ForbiddenError("Your account is not assigned to an active branch.")
        return BranchScope(scope, own["name"])

    matches = match_outlets(requested, outlets)
    if not matches:
        names = ", ".join(f"{o['name']} ({o['code']})" for o in outlets)
        raise NotFoundError(f"No branch matches '{requested}'. Branches: {names}.")
    if len(matches) > 1:
        options = [f"{o['name']} ({o['code']})" for o in matches]
        raise AmbiguousError(
            f"'{requested}' matches several branches: {', '.join(options)}. Which one?",
            options,
        )
    chosen = matches[0]
    ctx.resolve_outlet(chosen["id"])  # raises ForbiddenError for another branch
    return BranchScope(chosen["id"], chosen["name"])


_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "all",
        "any",
        "some",
        "of",
        "for",
        "in",
        "at",
        "and",
        "item",
        "items",
        "size",
        "sized",
    }
)


def _stem(word: str) -> str:
    """Naive English plural folding: 'sets' -> 'set', 'dresses' -> 'dress'."""
    if len(word) > 4 and word.endswith(("sses", "shes", "ches", "xes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def search_terms(query: str) -> list[str]:
    """Search words: every remaining word must match some field of the item.

    `_norm` keeps only [a-z0-9], so no LIKE wildcard (% or _) from the user can
    reach the pattern; the SQL adds the wildcards itself.
    """
    words = [_stem(w) for w in _norm(query).split() if w not in _STOPWORDS]
    # Jewellery is spelt both ways; match either.
    return [w.replace("jewelry", "jewel").replace("jewellery", "jewel") for w in words]


#: SQL fragment, used with `search_terms`: an item matches when every word
#: hits its product name, category, colour or SKU (substring), or is exactly
#: its size. One-letter words ("L", "M") only match sizes, so "kaftan L" does
#: not match every name containing an "l". `%(terms)s` is a text[] parameter,
#: so user text never becomes SQL.
MATCH_ALL_TERMS = """
    NOT EXISTS (
        SELECT 1 FROM unnest(%(terms)s::text[]) AS t(term)
        WHERE NOT (
            lower(coalesce(v.size, '')) = t.term
            OR (length(t.term) > 1 AND (
                p.name ILIKE '%%' || t.term || '%%' OR c.name ILIKE '%%' || t.term || '%%'
                OR coalesce(v.color, '') ILIKE '%%' || t.term || '%%'
                OR v.sku ILIKE '%%' || t.term || '%%'
            ))
        )
    )
"""


async def category_names(conn: AsyncConnection[DictRow]) -> list[str]:
    cursor = await conn.execute("SELECT name FROM copilot.categories ORDER BY name")
    return [row["name"] for row in await cursor.fetchall()]
