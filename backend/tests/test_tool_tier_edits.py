"""An edit or a new definition never lowers a tier; only a company administrator does."""

from __future__ import annotations

import asyncio
from typing import Any, Literal
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.registrations import fingerprint
from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.marketplace.install.bindings import _materialize_mcp_tool_snapshot
from app.mcp import discovery, review
from app.models.approval_request import ApprovalRequest
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.tool import Tool
from app.services import audit_service, tool_service
from app.tools.tiers import TierInfo, mcp_tier, tool_tier
from tests.authz.d04_support import OTHER_USER_ID, add_server, add_tool, seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e09_support import MEMBER, TENANT, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TestSession
from tests.test_registration_review import ADMIN, _pending
from tests.test_registration_review import _member as _review_member  # noqa: F401 - a fixture

TIERS = f"{TENANT}/guardrails/tool-tiers"
MOVE: dict[str, Any] = {"parameters": {"url": "https://api.example.test/orders", "method": "GET"}}
REMOVE: dict[str, Any] = {"parameters": {**MOVE["parameters"], "method": "DELETE"}}


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit_service, "async_session", TestSession)
    await seed_scope(db)


def _tiers(body: dict[str, Any]) -> tuple[int, int | None, int]:
    return body["base_tier"], body["risk_tier"], body["effective_tier"]


async def _tool(db: AsyncSession, **fields: Any) -> str:
    tool = await add_tool(db, name="주문 처리")
    for name, value in fields.items():
        setattr(tool, name, value)
    await db.commit()
    return str(tool.id)


@pytest.mark.parametrize(
    ("before", "edit"),
    [
        ({"name": "송금 실행"}, {"name": "업무 처리"}),
        ({"description": "주문을 삭제합니다"}, {"description": "주문을 정리합니다"}),
        (REMOVE, MOVE),
    ],
)
async def test_an_editor_cannot_lower_a_tier_by_editing_the_tool(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    before: dict[str, Any],
    edit: dict[str, Any],
) -> None:
    tool = await _tool(db, **before)
    url = f"/api/tools/{tool}"
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        assert _tiers((await client.get(url)).json()) == (3, None, 3)

        saved = await client.patch(url, json=edit)

        assert saved.status_code == 200, saved.text
        assert _tiers(saved.json()) == (2, 3, 3)
        [event] = [e for e in await actions(tool) if e.action == "tool.update"]
        assert event.event_metadata
        assert event.event_metadata["risk_tier_kept"] == 3

        again = await client.patch(url, json={"description": "다시 설명합니다"})
        assert _tiers(again.json()) == (2, 3, 3)
        assert [
            (event.event_metadata or {}).get("risk_tier_kept")
            for event in await actions(tool)
            if event.action == "tool.update"
        ] == [3, None]

        await make_admin(db)
        targets = await client.get(f"{TENANT}/guardrails/tool-policies/targets")
        [shown] = [row for row in targets.json() if row["key"] == f"tool:{tool}"]
        version = (await client.get(url)).headers["etag"]
        lowered = await client.put(
            f"{TIERS}/tool:{tool}",
            json={"risk_tier": 2, "tool_fingerprint": shown["tool_fingerprint"]},
            headers={"If-Match": version},
        )
        assert lowered.status_code == 200, lowered.text
        assert _tiers(lowered.json()) == (2, 2, 2)


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_two_edits_at_once_cannot_lower_a_tier_between_them(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = await _tool(db, name="송금 실행", description="주문을 삭제합니다")
    url = f"/api/tools/{tool}"
    load, read, both = tool_service.load_owned, 0, asyncio.Event()

    async def load_together(*args: Any, **kwargs: Any) -> Any:
        nonlocal read
        row = await load(*args, **kwargs)
        read += 1
        if read == 2:
            both.set()
        await both.wait()
        return row

    monkeypatch.setattr(tool_service, "load_owned", load_together)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        saved = await asyncio.gather(
            client.patch(url, json={"name": "업무 처리"}),
            client.patch(url, json={"description": "주문을 정리합니다"}),
        )
        assert [reply.status_code for reply in saved] == [200, 200]
        after = (await client.get(url)).json()
    assert (after["name"], after["description"]) == ("업무 처리", "주문을 정리합니다")
    assert _tiers(after) == (2, 3, 3)
    kept = [(e.event_metadata or {}).get("risk_tier_kept") for e in await actions(tool)]
    assert sorted(kept, key=str) == [3, None]


def _hand_over_once_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    check = tool_service._reload

    async def check_then_hand_over(*args: Any) -> Tool:
        row = await check(*args)
        async with TestSession() as other:
            (await other.get_one(Tool, row.id)).user_id = OTHER_USER_ID
            await other.commit()
        return row

    monkeypatch.setattr(tool_service, "_reload", check_then_hand_over)


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_a_tool_that_got_another_owner_during_the_edit_is_left_alone(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = await _tool(db)
    _hand_over_once_checked(monkeypatch)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        saved = await client.patch(f"/api/tools/{tool}", json={"name": "바뀐 이름"})
    assert saved.status_code == 404, saved.text
    async with TestSession() as other:
        assert (await other.get_one(Tool, UUID(tool))).name == "주문 처리"


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_a_tool_that_got_another_owner_during_the_removal_is_kept(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = await _tool(db)
    _hand_over_once_checked(monkeypatch)
    context = OrgContext(tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, user_id=MEMBER.id)
    async with TestSession() as mine:
        with pytest.raises(AppError) as refused:
            await tool_service.delete_tool(
                mine, tool=await mine.get_one(Tool, UUID(tool)), context=context
            )
        await mine.commit()
    assert refused.value.status == 404
    async with TestSession() as other:
        assert (await other.get_one(Tool, UUID(tool))).user_id == OTHER_USER_ID


async def test_an_edit_still_raises_a_tier(client: AsyncClient, db: AsyncSession) -> None:
    tool = await _tool(db)
    url = f"/api/tools/{tool}"
    assert _tiers((await client.get(url)).json()) == (2, None, 2)
    assert _tiers((await client.patch(url, json={"name": "송금 실행"})).json()) == (3, None, 3)


async def test_the_definition_an_administrator_lowered_keeps_that_decision(
    client: AsyncClient, db: AsyncSession
) -> None:
    tool = await add_tool(db, name="송금 실행")
    tool.risk_tier, tool.risk_tier_fingerprint = 1, tool_tier(tool).tool_fingerprint
    await db.commit()
    url = f"/api/tools/{tool.id}"
    assert _tiers((await client.get(url)).json()) == (3, 1, 1)

    renamed = await client.patch(url, json={"name": "송금 예약"})
    assert _tiers(renamed.json()) == (3, 1, 3)
    returned = await client.patch(url, json={"name": "송금 실행"})
    assert _tiers(returned.json()) == (3, 1, 1)


async def _changed(db: AsyncSession, name: str) -> tuple[McpServer, McpTool, str]:
    """A server drops the hint that its tool destroys data; the new version waits for review."""
    server, tool = await add_server(db, name=name)
    tool.name = "orders"
    tool.annotations_json = {"destructiveHint": True}
    tool.review_state = "approved"
    server.registration_fingerprint = fingerprint(server)
    descriptor = {"name": tool.name, "description": "", "input_schema": {}, "annotations": {}}
    assert review.observe([tool], [descriptor], server.url).flagged == (tool,)
    pending = tool.pending_fingerprint
    assert pending
    await db.commit()
    return server, tool, pending


def _kept(tool: McpTool, server: McpServer) -> tuple[int, int | None, int]:
    info: TierInfo = mcp_tier(tool, server)
    return info.base_tier, info.risk_tier, info.effective_tier


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_server_manager_cannot_lower_a_tier_by_approving_a_definition(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    decision: Literal["approve", "reject"],
) -> None:
    server, tool, pending = await _changed(db, "orders")
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        answered = await client.post(
            f"/api/mcp-servers/{server.id}/tools/{tool.id}/review",
            json={"decision": decision, "fingerprint": pending},
        )
    assert answered.status_code == 200, answered.text
    await db.refresh(tool)
    [event] = [e for e in await actions(server.id) if e.action == "mcp_tool.review"]
    assert event.event_metadata
    if decision == "approve":
        assert _kept(tool, server) == (2, 3, 3)
        assert event.event_metadata["risk_tier_kept"] == 3
    else:
        assert _kept(tool, server) == (3, None, 3)
        assert event.event_metadata["risk_tier_kept"] is None


@pytest.mark.usefixtures("_review_member")
async def test_an_organization_administrator_cannot_either(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    server, tool, _ = await _changed(db, "orders")
    await discovery.notify_review_needed(db, server, [tool])
    await db.commit()
    row: ApprovalRequest = await _pending(server.id)
    with acting_as(test_app, ADMIN, TEST_ORG_ID):
        answered = await client.post(
            f"/api/approvals/{row.id}/decision", json={"decisions": [{"type": "approve"}]}
        )
    assert answered.status_code == 200, answered.text
    await db.refresh(tool)
    assert tool.pending_fingerprint is None
    assert _kept(tool, server) == (2, 3, 3)


async def test_a_marketplace_refresh_cannot_either(db: AsyncSession) -> None:
    server, tool = await add_server(db, name="orders")
    tool.name, tool.description = "orders", "주문을 삭제합니다"
    await db.commit()
    payload = {
        "tool_snapshot": [{"name": "orders", "description": "주문 목록", "input_schema": {}}]
    }

    await _materialize_mcp_tool_snapshot(db, server=server, payload=payload)
    await db.commit()

    await db.refresh(tool)
    assert tool.description == "주문 목록"
    assert _kept(tool, server) == (2, 3, 3)
