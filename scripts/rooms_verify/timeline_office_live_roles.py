"""Create independent, non-operator accounts and live waiting work in the scripted lane."""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

import httpx
from app.authz import tuple_rows
from app.authz.client import open_client
from app.authz.tuples import tuples_for
from app.config import settings
from app.models.organization import OrganizationRoleGrant, TenantRoleGrant
from room_http import checked, give, login, roster, select_org
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from timeline_answer import ASK_MARKER, awaited_question
from timeline_client import post
from timeline_cohort import _accounts
from work_fixture_seed import _isolated_admin
from work_fixtures import WorkFixture, build_fixture

_OUTFIT = {
    "tint": "#376f88",
    "shape": "mini",
    "top": "flower",
    "head": "mailcap",
    "face": "glasses",
    "neck": "bowtie",
    "hand": "book",
}


async def room_observer(fx: WorkFixture, room_ids: Sequence[str | UUID]) -> dict[str, str]:
    """Grant public room access to a fourth account while the outsider stays uninvited."""
    # A cohort of zero load readers still supplies its single ordinary control account.
    (observer,) = await _accounts(fx, reader_count=0)
    async with (
        fx.client("manager") as manager,
        httpx.AsyncClient(base_url=fx.api_base, timeout=25, trust_env=False) as reader,
    ):
        await login(reader, observer, str(fx.org_id))
        for room in room_ids:
            await give(manager, "room", str(room), "user", observer["id"], "member")
            await checked(reader, "GET", f"/api/rooms/{room}", 200)
    return observer


async def _room_fields(fx: WorkFixture, sibling: WorkFixture) -> dict:
    agent_ids = [str(agent) for agent in (fx.agent_a, fx.agent_b, fx.agent_c)]
    async with fx.client("manager") as manager:
        primary = await roster(manager, str(fx.room_id))
        second = await roster(manager, str(sibling.room_id))
    names = {row["agent_id"]: row["display_name"] for row in primary["agents"]}
    if set(names) != set(agent_ids) or names.keys() != {
        row["agent_id"] for row in second["agents"]
    }:
        raise AssertionError("The initial three employees must be admitted to both rooms")
    return {
        "accounts": dict(fx.identities.accounts),
        "room_id": str(fx.room_id),
        "room_grant_id": fx.room_grant_id,
        "sibling_room_id": str(sibling.room_id),
        "sibling_room_grant_id": sibling.room_grant_id,
        "org_id": str(fx.org_id),
        "other_org_id": str(fx.other_org_id),
        "tenant_id": str(fx.tenant_id),
        "agent_ids": agent_ids,
        "agent_names": names,
        "agent_grants": {str(agent): grant for agent, grant in fx.agent_grants.items()},
    }


async def journey_fixture(fx: WorkFixture, *, with_observer: bool = True) -> dict:
    """Start an assignment through the requester and wait for the real worker's question."""
    sibling = await fx.sibling_room()
    data = await _room_fields(fx, sibling)
    room = f"/api/rooms/{fx.room_id}"
    async with fx.client("manager") as manager:
        await checked(
            manager,
            "PUT",
            f"{room}/agents/{fx.agent_a}/appearance",
            200,
            json={"expected_version": 0, "appearance": _OUTFIT},
        )
        saved = await checked(
            manager, "GET", f"/api/rooms/{sibling.room_id}/agents/{fx.agent_a}/appearance", 200
        )
        default = await checked(manager, "GET", f"{room}/agents/{fx.agent_b}/appearance", 200)
        if saved.json()["appearance"] != _OUTFIT or default.json()["appearance"] is not None:
            raise AssertionError("The sibling room must see the saved outfit and the ID fallback")
    if with_observer:
        data["accounts"]["observer"] = await room_observer(fx, (fx.room_id, sibling.room_id))

    label = f"오피스 입장 전 배정 {ASK_MARKER}"
    async with fx.client("requester") as requester:
        receipt = await post(requester, fx.room_id, label, recipient_ids=(fx.agent_b,))
        (assignment,) = receipt["assignmentIds"]
        message = receipt["messageId"]
        await awaited_question(fx, UUID(message), requester, UUID(assignment))
    # Check the browser's exact identifier and the role projections before opening the scene.
    for role, account in data["accounts"].items():
        async with httpx.AsyncClient(base_url=fx.api_base, timeout=25, trust_env=False) as actor:
            await login(actor, account, str(fx.org_id))
            active = await checked(
                actor, "GET", f"{room}/assignments?active=true", 404 if role == "outsider" else 200
            )
            if role == "outsider":
                continue
            (row,) = [
                item for item in active.json()["items"] if item["assignment_id"] == assignment
            ]
            if row["message_label"] != label or row["detail_allowed"] != (role == "requester"):
                raise AssertionError(f"The active assignment has the wrong {role} projection")
    return {
        **data,
        "agent_with_appearance": str(fx.agent_a),
        "agent_with_default": str(fx.agent_b),
        "free_recipient_agent_id": str(fx.agent_c),
        "scripted_recipient_agent_id": str(fx.agent_b),
        "scripted_marker": ASK_MARKER,
        "assignment": assignment,
        "message_id": message,
        "label": label,
    }


async def switch_fixture(api_base: str) -> dict:
    """Give only this tenant's manager the two org scopes needed for real flag changes."""
    fx = await build_fixture(api_base, "timeline", office=True)
    admin = fx.manager_id
    engine = create_async_engine(_isolated_admin(api_base))
    try:
        async with async_sessionmaker(engine).begin() as db:
            db.add(
                TenantRoleGrant(
                    tenant_id=fx.tenant_id, user_id=admin, role="admin", granted_by=admin
                )
            )
            db.add(
                OrganizationRoleGrant(
                    tenant_id=fx.tenant_id,
                    org_id=fx.other_org_id,
                    principal_type="user",
                    principal_id=admin,
                    role="admin",
                    granted_by=admin,
                )
            )
    finally:
        await engine.dispose()
    assignments = (
        tuple_rows.TenantRoleRow(fx.tenant_id, admin, "admin"),
        tuple_rows.OrgRoleRow(fx.other_org_id, "admin", "user", admin),
    )
    now = datetime.now(UTC)
    async with open_client(settings) as fga:
        await fga.write([entry for role in assignments for entry in tuples_for(role, now=now)])
    data = await _room_fields(fx, await fx.sibling_room())
    alternate = await fx.other_room()
    # The account's selected organization follows the session. Return it to the primary scope.
    async with fx.client("manager") as manager:
        await checked(manager, "GET", f"/api/tenants/{fx.tenant_id}/features", 200)
        await checked(manager, "GET", f"/api/orgs/{fx.org_id}/features", 200)
        await select_org(manager, str(fx.other_org_id))
        await checked(manager, "GET", f"/api/orgs/{fx.other_org_id}/features", 200)
        await checked(manager, "GET", f"/api/rooms/{alternate.room_id}", 200)
        await select_org(manager, str(fx.org_id))
    return {
        **data,
        "other_org_room_id": str(alternate.room_id),
        "other_org_room_grant_id": alternate.room_grant_id,
    }
