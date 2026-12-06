from uuid import uuid4

import pytest
from pydantic import ValidationError

from copilot.context import NO_OUTLET_SENTINEL, Role, TenantContext
from copilot.errors import ForbiddenError

SHOP, USER, OUTLET_A, OUTLET_B = uuid4(), uuid4(), uuid4(), uuid4()


def test_admin_sees_whole_shop_and_may_pick_any_branch():
    ctx = TenantContext(shop_id=SHOP, user_id=USER, role=Role.ADMIN)
    assert ctx.outlet_scope is None
    assert ctx.resolve_outlet(None) is None
    assert ctx.resolve_outlet(OUTLET_B) == OUTLET_B


@pytest.mark.parametrize("role", [Role.MANAGER, Role.STAFF])
def test_scoped_roles_are_pinned_to_their_branch(role):
    ctx = TenantContext(shop_id=SHOP, user_id=USER, role=role, outlet_id=OUTLET_A)
    assert ctx.outlet_scope == OUTLET_A
    assert ctx.resolve_outlet(None) == OUTLET_A
    assert ctx.resolve_outlet(OUTLET_A) == OUTLET_A


def test_scoped_role_asking_for_another_branch_is_refused_not_silently_rescoped():
    ctx = TenantContext(shop_id=SHOP, user_id=USER, role=Role.STAFF, outlet_id=OUTLET_A)
    with pytest.raises(ForbiddenError):
        ctx.resolve_outlet(OUTLET_B)


def test_scoped_role_without_outlet_fails_closed():
    ctx = TenantContext(shop_id=SHOP, user_id=USER, role=Role.STAFF)
    assert ctx.outlet_scope == NO_OUTLET_SENTINEL


def test_admin_with_outlet_is_rejected():
    with pytest.raises(ValidationError):
        TenantContext(shop_id=SHOP, user_id=USER, role=Role.ADMIN, outlet_id=OUTLET_A)


def test_context_is_immutable():
    ctx = TenantContext(shop_id=SHOP, user_id=USER, role=Role.ADMIN)
    with pytest.raises(ValidationError):
        ctx.shop_id = uuid4()  # type: ignore[misc]


def test_from_claims_builds_scoped_context():
    ctx = TenantContext.from_claims(
        {"shop_id": str(SHOP), "user_id": str(USER), "role": "manager", "outlet_id": str(OUTLET_A)}
    )
    assert ctx.role is Role.MANAGER and ctx.outlet_scope == OUTLET_A


@pytest.mark.parametrize("role", ["super_admin", "customer", "", None])
def test_from_claims_rejects_non_tenant_roles(role):
    with pytest.raises(ValidationError):
        TenantContext.from_claims({"shop_id": str(SHOP), "user_id": str(USER), "role": role})


def test_from_claims_requires_shop():
    with pytest.raises(ValidationError):
        TenantContext.from_claims({"user_id": str(USER), "role": "admin"})
