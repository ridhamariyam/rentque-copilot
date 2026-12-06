"""Fixed ids for the fake "Demo Bridal Rentals" business, and its users' contexts.

Ids are uuid5 of readable names, so the seed, the CLI and the evals agree on
them without a lookup (the read-only role cannot read `users` anyway).
"""

from __future__ import annotations

import uuid

from copilot.context import Role, TenantContext

_NAMESPACE = uuid.UUID("6f1d3c52-8a3e-4c1e-9b8e-2a5d7f0c4e11")


def demo_id(name: str) -> uuid.UUID:
    return uuid.uuid5(_NAMESPACE, name)


DEMO_SHOP_NAME = "Demo Bridal Rentals"
DEMO_SHOP_ID = demo_id("shop:demo")
OTHER_SHOP_NAME = "Other Tenant Rentals"
OTHER_SHOP_ID = demo_id("shop:other")

#: code -> branch name. "Branch N" in a question resolves to code BRN.
DEMO_OUTLETS: dict[str, str] = {
    "BR1": "MG Road, Kochi",
    "BR2": "Edappally, Kochi",
    "BR3": "Round North, Thrissur",
    "BR4": "Mavoor Road, Kozhikode",
}


def outlet_id(code: str, shop: str = "demo") -> uuid.UUID:
    return demo_id(f"outlet:{shop}:{code}")


def user_id(role: Role, branch: int | None = None) -> uuid.UUID:
    return demo_id(f"user:{role.value}:{branch or 0}")


def demo_context(role: Role | str = Role.ADMIN, branch: int | None = None) -> TenantContext:
    """The context of a seeded demo user: the owner, or a branch manager/staff member."""
    role = Role(role)
    if role is Role.ADMIN:
        return TenantContext(shop_id=DEMO_SHOP_ID, user_id=user_id(role), role=role)
    if branch is None or f"BR{branch}" not in DEMO_OUTLETS:
        raise ValueError(f"a {role.value} needs a branch number 1-{len(DEMO_OUTLETS)}")
    return TenantContext(
        shop_id=DEMO_SHOP_ID,
        user_id=user_id(role, branch),
        role=role,
        outlet_id=outlet_id(f"BR{branch}"),
    )
