"""Who is asking: the tenant/branch scope every tool runs under.

A `TenantContext` is built by the server from a trusted source (week 1: the
CLI's demo identities; week 2: a short-lived token signed by Rentque's
server) and handed to tools through LangGraph's `RunnableConfig`. It is never
built from anything the model or the browser sends, so a prompt like "show
me shop X's bookings" has no way to widen the scope.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from copilot.errors import ForbiddenError


class Role(StrEnum):
    """Rentque tenant roles that may use the copilot.

    `super_admin` (platform, no shop) and `customer` are deliberately absent:
    `TenantContext` refuses to be built for them.
    """

    ADMIN = "admin"
    MANAGER = "manager"
    STAFF = "staff"


#: Mirrors Rentque's `OUTLET_SCOPED_ROLES` (src/server/auth/guard.ts).
OUTLET_SCOPED_ROLES: frozenset[Role] = frozenset({Role.MANAGER, Role.STAFF})

#: Mirrors Rentque's `NO_OUTLET_SENTINEL`: an outlet-scoped user with no outlet
#: assigned is scoped to *nothing* (fail closed), not to everything.
NO_OUTLET_SENTINEL = UUID("00000000-0000-0000-0000-000000000000")


class TenantContext(BaseModel):
    """The signed-in user's identity and data scope. Immutable."""

    model_config = ConfigDict(frozen=True)

    shop_id: UUID
    user_id: UUID
    role: Role
    outlet_id: UUID | None = None

    @model_validator(mode="after")
    def _admin_has_no_outlet_scope(self) -> TenantContext:
        # An admin's `outlet_id` would be ignored by `outlet_scope`; reject it
        # instead so a mis-built context cannot look narrower than it is.
        if self.role is Role.ADMIN and self.outlet_id is not None:
            raise ValueError("an admin context must not carry an outlet_id")
        return self

    @classmethod
    def from_claims(cls, claims: Mapping[str, object]) -> TenantContext:
        """Build from verified token claims (`shop_id`, `user_id`, `role`, `outlet_id`).

        The caller must verify the token's signature and expiry first; this
        only validates shape. Unknown roles (super_admin, customer) raise.
        """
        return cls.model_validate(
            {
                "shop_id": claims.get("shop_id"),
                "user_id": claims.get("user_id"),
                "role": claims.get("role"),
                "outlet_id": claims.get("outlet_id") or None,
            }
        )

    @property
    def is_outlet_scoped(self) -> bool:
        return self.role in OUTLET_SCOPED_ROLES

    @property
    def outlet_scope(self) -> UUID | None:
        """The outlet every query must be narrowed to, or None for the whole shop."""
        if not self.is_outlet_scoped:
            return None
        return self.outlet_id or NO_OUTLET_SENTINEL

    def resolve_outlet(self, requested: UUID | None) -> UUID | None:
        """Reconcile a requested branch with what this user may see.

        Mirrors Rentque's `resolveOutletScope`: a scoped user asking for a
        different branch is refused outright, because silently returning an
        empty result reads as "there is nothing there".
        """
        scope = self.outlet_scope
        if scope is None:
            return requested
        if requested is not None and requested != scope:
            raise ForbiddenError(
                "You can only view your own branch's data. Ask a manager of that "
                "branch or the business owner."
            )
        return scope
