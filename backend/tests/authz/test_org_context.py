"""Membership, saved preference and explicit cookie boundary regressions."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import resolve_org_context
from app.exceptions import AppError
from app.models.organization import OrganizationMember, Tenant, TenantMember
from app.models.user import User

if TYPE_CHECKING:
    from tests.authz.org_context_fixture import OrgFixture

pytest_plugins = ["tests.authz.org_context_fixture"]


async def test_saved_preference_is_used_when_cookie_is_absent(
    db: AsyncSession,
    org_fixture: OrgFixture,
) -> None:
    context = await resolve_org_context(db, org_fixture.user, cookie=None)
    assert context.org_id == org_fixture.first and context.tenant_id == org_fixture.tenant


@pytest.mark.parametrize("cookie", ["malformed", "foreign"])
async def test_explicit_invalid_cookie_is_denied_instead_of_silently_falling_back(
    db: AsyncSession,
    org_fixture: OrgFixture,
    cookie: str,
) -> None:
    selected = str(org_fixture.foreign) if cookie == "foreign" else cookie
    with pytest.raises(AppError) as error:
        await resolve_org_context(db, org_fixture.user, cookie=selected)
    assert error.value.status == 403 and error.value.code == "forbidden"


async def test_membership_removal_is_visible_on_the_next_resolution(
    db: AsyncSession,
    org_fixture: OrgFixture,
) -> None:
    await resolve_org_context(db, org_fixture.user, cookie=str(org_fixture.first))
    member = await db.get(OrganizationMember, (org_fixture.first, org_fixture.user.id))
    assert member is not None
    member.status = "removed"
    await db.commit()
    with pytest.raises(AppError) as error:
        await resolve_org_context(db, org_fixture.user, cookie=str(org_fixture.first))
    assert error.value.status == 403


async def test_stale_saved_preference_falls_back_to_an_active_membership(
    db: AsyncSession,
    org_fixture: OrgFixture,
) -> None:
    member = await db.get(OrganizationMember, (org_fixture.first, org_fixture.user.id))
    assert member is not None
    member.status = "removed"
    await db.commit()
    context = await resolve_org_context(db, org_fixture.user, cookie=None)
    assert context.org_id == org_fixture.second


async def test_company_removal_blocks_context_even_when_org_member_remains_active(
    db: AsyncSession,
    org_fixture: OrgFixture,
) -> None:
    member = await db.get(TenantMember, (org_fixture.tenant, org_fixture.user.id))
    assert member is not None
    member.status = "removed"
    await db.commit()
    with pytest.raises(AppError) as error:
        await resolve_org_context(db, org_fixture.user, cookie=str(org_fixture.first))
    assert error.value.status == 403


async def test_company_suspension_uses_the_specific_suspension_error(
    db: AsyncSession,
    org_fixture: OrgFixture,
) -> None:
    tenant = await db.get(Tenant, org_fixture.tenant)
    assert tenant is not None
    tenant.status = "suspended"
    await db.commit()
    with pytest.raises(AppError) as error:
        await resolve_org_context(db, org_fixture.user, cookie=str(org_fixture.first))
    assert error.value.status == 403 and error.value.code == "tenant_suspended"


async def test_suspended_only_company_without_preference_reports_suspension(
    db: AsyncSession,
    org_fixture: OrgFixture,
) -> None:
    tenant = await db.get(Tenant, org_fixture.tenant)
    other = await db.get(OrganizationMember, (org_fixture.second, org_fixture.user.id))
    user = await db.get(User, org_fixture.user.id)
    assert tenant is not None and other is not None and user is not None
    tenant.status = "suspended"
    other.status = "removed"
    user.last_active_org_id = None
    await db.commit()
    with pytest.raises(AppError) as error:
        await resolve_org_context(db, org_fixture.user, cookie=None)
    assert error.value.status == 403 and error.value.code == "tenant_suspended"


async def test_platform_operator_cannot_select_a_foreign_organization(
    db: AsyncSession,
    org_fixture: OrgFixture,
) -> None:
    operator = replace(org_fixture.user, is_super_user=True)
    with pytest.raises(AppError) as error:
        await resolve_org_context(db, operator, cookie=str(org_fixture.foreign))
    assert error.value.status == 403


async def test_no_remaining_membership_returns_no_organization_conflict(
    db: AsyncSession,
    org_fixture: OrgFixture,
) -> None:
    for org in (org_fixture.first, org_fixture.second):
        member = await db.get(OrganizationMember, (org, org_fixture.user.id))
        assert member is not None
        member.status = "removed"
    user = await db.get(User, org_fixture.user.id)
    assert user is not None
    user.last_active_org_id = None
    await db.commit()
    with pytest.raises(AppError) as error:
        await resolve_org_context(db, org_fixture.user, cookie=None)
    assert error.value.status == 409 and error.value.code == "no_organization"
