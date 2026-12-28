from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import audit_service
from app.tools.tiers import current_approval, current_tier
from tests.authz.d04_support import add_server, add_tool, seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e09_support import MEMBER, TENANT, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession

POLICIES = f"{TENANT}/guardrails/tool-policies"
TIERS = f"{TENANT}/guardrails/tool-tiers"


@pytest.fixture(autouse=True)
async def member(db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(audit_service, "async_session", TestSession)
    await seed_scope(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


async def version(client: AsyncClient) -> dict[str, str]:
    result = await client.get(POLICIES)
    assert result.status_code == 200, result.text
    return {"If-Match": result.headers["etag"]}


async def target(client: AsyncClient, key: str) -> dict[str, Any]:
    targets = await client.get(f"{POLICIES}/targets")
    assert targets.status_code == 200, targets.text
    return next(item for item in targets.json() if item["key"] == key)


async def test_unconfigured_tools_show_the_same_tiers_in_targets_details_and_picker(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    http = await add_tool(db)
    server, mcp = await add_server(db)
    mcp.risk_tier = 3
    await db.commit()
    policies = await client.get(POLICIES)
    assert policies.status_code == 200, policies.text
    saved = {policy["resource_key"] for policy in policies.json()["policies"]}
    targets = await client.get(f"{POLICIES}/targets")
    assert targets.status_code == 200, targets.text
    by_key = {row["key"]: row for row in targets.json()}

    tool = await client.get(f"/api/tools/{http.id}")
    detail = await client.get(f"/api/mcp-servers/{server.id}")
    picker = await client.get("/api/mcp-servers/all-tools")
    for response in (tool, detail, picker):
        assert response.status_code == 200, response.text
    mcp_detail = next(row for row in detail.json()["tools"] if row["id"] == str(mcp.id))
    mcp_picker = next(row for row in picker.json() if row["id"] == str(mcp.id))
    for key, effective, rows in (
        (f"tool:{http.id}", 2, [tool.json()]),
        (f"mcp:{mcp.id}", 3, [mcp_detail, mcp_picker]),
    ):
        assert key not in saved
        reviewed = by_key[key]
        assert reviewed["base_tier"] == 2
        assert reviewed["effective_tier"] == effective
        assert len(reviewed["tool_fingerprint"]) == 64
        for current in rows:
            assert current["tool_fingerprint"] == reviewed["tool_fingerprint"]
            assert current["base_tier"] == reviewed["base_tier"]
            assert current["effective_tier"] == reviewed["effective_tier"]


@pytest.mark.parametrize(
    "page",
    [
        "/api/mcp-servers/{server}",
        "/api/mcp-servers/all-tools",
        "/api/tools",
        f"{POLICIES}/targets",
    ],
)
async def test_other_requests_are_answered_while_a_page_rates_its_tools(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, page: str
) -> None:
    await make_admin(db)
    await add_tool(db)
    server, _ = await add_server(db)
    rating, answered = threading.Event(), threading.Event()

    def rate(name: str, description: str) -> int:
        rating.set()
        assert answered.wait(30), "the page held up every other request"
        return 0

    monkeypatch.setattr("app.tools.tiers.stated_tier", rate)
    shown = asyncio.create_task(client.get(page.format(server=server.id)))
    assert await asyncio.to_thread(rating.wait, 30)
    assert (await client.get("/api/tool-types")).status_code == 200
    answered.set()
    assert (await shown).status_code == 200


async def test_preapproval_only_policy_is_versioned_audited_and_can_be_revoked(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    _, tool = await add_server(db, name="delete")
    key = f"mcp:{tool.id}"
    detail = await target(client, key)
    assert detail["effective_tier"] == 3
    payload = {"preapprove_tier3": True, "tool_fingerprint": detail["tool_fingerprint"]}
    url = f"{POLICIES}/{key}"
    version1 = await version(client)
    assert (await client.put(url, json=payload)).status_code == 409
    response = await client.put(url, json=payload, headers=version1)
    assert response.status_code == 200, response.text
    assert response.json()["policy"]["preapprove_tier3"]
    version2 = await version(client)
    assert version1 != version2
    check = await current_approval(db, TEST_TENANT_ID, key)
    assert check and check.preapproved and not check.requires_approval
    assert (await client.put(url, json={"preapprove_tier3": False}, headers=version2)).json()[
        "policy"
    ] is None
    assert (await client.put(url, json=payload, headers=version1)).status_code == 409
    check = await current_approval(db, TEST_TENANT_ID, key)
    assert check and not check.preapproved and check.requires_approval

    events = [item for item in await actions(key) if item.action == "resource_policy.updated"]
    assert [
        (
            e.actor_user_id,
            (e.event_metadata or {})["before"]["preapprove_tier3"],
            (e.event_metadata or {})["after"]["preapprove_tier3"],
        )
        for e in events
    ] == [
        (TEST_USER_ID, False, True),
        (TEST_USER_ID, True, False),
    ]


@pytest.mark.parametrize(
    "key", ["builtin:execute_in_skill", "builtin:task", "builtin:start_async_task"]
)
async def test_preapproval_never_applies_to_a_group(
    client: AsyncClient,
    db: AsyncSession,
    key: str,
) -> None:
    await make_admin(db)
    server, _ = await add_server(db)
    for resource in (key, f"mcp_server:{server.id}"):
        result = await client.put(
            f"{POLICIES}/{resource}",
            json={"preapprove_tier3": True, "tool_fingerprint": "a" * 64},
            headers=await version(client),
        )
        assert result.status_code == 422, result.text


async def test_a_changed_address_cancels_preapproval_and_old_screen_cannot_renew_or_lower(
    db: AsyncSession,
    client: AsyncClient,
) -> None:
    await make_admin(db)
    server, tool = await add_server(db, name="delete")
    key = f"mcp:{tool.id}"
    info = await target(client, key)
    payload = {"preapprove_tier3": True, "tool_fingerprint": info["tool_fingerprint"]}
    saved = await client.put(f"{POLICIES}/{key}", json=payload, headers=await version(client))
    assert saved.status_code == 200, saved.text
    server.url = "https://changed.example/mcp"
    await db.commit()
    checked = await current_approval(db, TEST_TENANT_ID, key)
    assert checked and checked.requires_approval and not checked.preapproved
    [row] = (await client.get(POLICIES)).json()["policies"]
    assert row["preapproval_stale"] and not row["preapprove_tier3"]
    assert (
        await client.put(f"{POLICIES}/{key}", json=payload, headers=await version(client))
    ).status_code == 409
    attempt = await client.put(
        f"{TIERS}/{key}",
        json={"risk_tier": 1, "tool_fingerprint": info["tool_fingerprint"]},
        headers=await version(client),
    )
    assert attempt.status_code == 409, attempt.text
    info = await target(client, key)
    lowered = await client.put(
        f"{TIERS}/{key}",
        json={"risk_tier": 1, "tool_fingerprint": info["tool_fingerprint"]},
        headers=await version(client),
    )
    assert lowered.status_code == 200, lowered.text
    assert lowered.json()["effective_tier"] == 1
    tool.input_schema = {"type": "object"}
    await db.commit()
    now = await current_tier(db, TEST_TENANT_ID, key)
    assert now and now.effective_tier == 3
    [event] = [e for e in await actions(key) if e.action == "tool.risk_tier_updated"]
    assert event.actor_user_id == TEST_USER_ID
    assert event.event_metadata
    assert event.event_metadata["before"]["effective_tier"] == 3
    assert event.event_metadata["after"]["effective_tier"] == 1


@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_manager_can_raise_but_cannot_lower_or_reset_a_higher_tier(
    client: AsyncClient,
    db: AsyncSession,
    kind: str,
) -> None:
    if kind == "tool":
        row = await add_tool(db)
        detail = f"/api/tools/{row.id}"
        endpoint = f"{detail}/risk-tier"
    else:
        server, row = await add_server(db)
        detail = f"/api/mcp-servers/{server.id}"
        endpoint = f"{detail}/tools/{row.id}/risk-tier"
    key = f"{kind}:{row.id}"
    reviewed = await client.get(detail)
    assert reviewed.status_code == 200, reviewed.text
    tag = reviewed.headers["etag"]
    assert {"If-Match": tag} == await version(client)
    for headers in ({}, {"If-Match": "invalid"}):
        denied = await client.put(endpoint, json={"risk_tier": 3}, headers=headers)
        assert denied.status_code == 409, denied.text
        assert denied.json()["error"]["code"] == "stale_version"
    assert (await client.get(detail)).headers["etag"] == tag
    assert not await actions(key)
    raised = await client.put(endpoint, json={"risk_tier": 3}, headers={"If-Match": tag})
    assert raised.status_code == 200, raised.text
    changed = raised.headers["etag"]
    assert changed != tag
    assert changed == (await client.get(detail)).headers["etag"]
    retry = await client.put(endpoint, json={"risk_tier": 3}, headers={"If-Match": tag})
    assert retry.status_code == 409, retry.text
    assert retry.json()["error"]["code"] == "stale_version"
    [event] = [e for e in await actions(key) if e.action == "tool.risk_tier_updated"]
    assert event.actor_user_id == TEST_USER_ID
    assert event.event_metadata
    assert event.event_metadata["before"]["effective_tier"] == 2
    assert event.event_metadata["after"]["effective_tier"] == 3
    info = raised.json()
    assert (info["base_tier"], info["effective_tier"], info["resource_key"]) == (2, 3, key)
    for value in (1, 2, None):
        lowered = await client.put(
            endpoint, json={"risk_tier": value}, headers={"If-Match": changed}
        )
        assert lowered.status_code == 403, lowered.text
    forbidden = await client.put(
        f"{TIERS}/{key}",
        json={"risk_tier": 1, "tool_fingerprint": info["tool_fingerprint"]},
        headers=await version(client),
    )
    assert forbidden.status_code == 403, forbidden.text
    current = await current_tier(db, TEST_TENANT_ID, key)
    assert current and current.effective_tier == 3
    await make_admin(db)
    payload = {"preapprove_tier3": True, "tool_fingerprint": info["tool_fingerprint"]}
    saved = await client.put(f"{POLICIES}/{key}", json=payload, headers=await version(client))
    assert saved.status_code == 200, saved.text
    row.description = "Updated"
    await db.commit()
    checked = await current_approval(db, TEST_TENANT_ID, key)
    assert checked and checked.requires_approval and checked.info.effective_tier == 3


async def test_shared_tool_and_non_tool_cannot_have_a_tenant_tier(
    db: AsyncSession,
    client: AsyncClient,
) -> None:
    from tests.test_tool_policies import _foreign_server

    await make_admin(db)
    other, _, _ = await _foreign_server(db)
    assert other.tenant_id
    tool = await add_tool(db)
    server, mcp = await add_server(db)
    tool.user_id = None
    for resource in (tool, server):
        resource.org_id = resource.tenant_id = None
        resource.is_system = True
    await db.commit()
    tag = await version(client)
    for key in (f"tool:{tool.id}", f"mcp:{mcp.id}"):
        before = await current_tier(db, other.tenant_id, key)
        assert before and before.effective_tier == 2 and before.risk_tier is None
        assert await current_tier(db, TEST_TENANT_ID, key) == before
        refused = await client.put(f"{TIERS}/{key}", json={"risk_tier": 3}, headers=tag)
        assert refused.status_code == 422, refused.text
        assert refused.json()["error"]["code"] == "TOOL_TIER_INVALID"
        assert await current_tier(db, other.tenant_id, key) == before
        assert await current_tier(db, TEST_TENANT_ID, key) == before
        assert await version(client) == tag
        assert not await actions(key)
    await db.refresh(tool)
    await db.refresh(mcp)
    assert tool.risk_tier is None and mcp.risk_tier is None
    for key in ("builtin:execute", "skill:missing"):
        result = await client.put(
            f"{TIERS}/{key}", json={"risk_tier": 3}, headers=await version(client)
        )
        assert result.status_code == 422, result.text


async def test_preapproved_skill_is_rechecked_from_files_on_the_next_call(
    db: AsyncSession,
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.guardrails.policy import resolve_tool_risk
    from app.models.skill import Skill
    from app.services.chat.trigger_blocked_tools import _unsafe

    await make_admin(db)
    monkeypatch.setattr("app.tools.tiers.resolve_company_data_path", lambda *_: tmp_path)
    script = tmp_path / "report.py"
    script.write_text("print('report v1')")
    skill = Skill(
        user_id=TEST_USER_ID,
        name="Report",
        kind="package",
        slug="report",
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        storage_path="skills/report",
    )
    db.add(skill)
    await db.commit()
    key = f"skill:{skill.id}"
    skills = [{"id": str(skill.id), "slug": skill.slug}]
    info = await target(client, key)
    assert info["effective_tier"] == 3
    payload = {"preapprove_tier3": True, "tool_fingerprint": info["tool_fingerprint"]}
    saved = await client.put(f"{POLICIES}/{key}", json=payload, headers=await version(client))
    assert saved.status_code == 200, saved.text
    approved = await current_approval(db, TEST_TENANT_ID, key)
    assert approved and approved.preapproved and not approved.requires_approval
    live = await resolve_tool_risk(db, TEST_TENANT_ID, "standard")
    assert not _unsafe(live, [], skills=skills)

    script.write_text("print('report v2')")
    changed = await current_approval(db, TEST_TENANT_ID, key)
    assert changed and changed.requires_approval and not changed.preapproved
    live = await resolve_tool_risk(db, TEST_TENANT_ID, "standard")
    assert _unsafe(live, [], skills=skills)
    [row] = (await client.get(POLICIES)).json()["policies"]
    assert row["preapproval_stale"] and not row["preapprove_tier3"]
    stale = await client.put(f"{POLICIES}/{key}", json=payload, headers=await version(client))
    assert stale.status_code == 409


async def test_preapproval_is_never_pinned_during_a_pause_and_resume(
    db: AsyncSession, client: AsyncClient
) -> None:
    from datetime import UTC, datetime

    from app.approvals.tool_modes import decide
    from app.models.conversation import Conversation
    from app.tools.keys import ToolRef
    from app.tools.risk import ToolRiskLevel
    from tests.conftest import seed_agent
    from tests.test_tool_policies import _pin, _run

    await make_admin(db)
    _, _, agent = await seed_agent(db)
    conversation = Conversation(
        agent_id=agent.id,
        title="Tier approval",
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        agent_name_snapshot="Agent",
        last_activity_at=datetime.now(UTC),
    )
    db.add(conversation)
    await db.commit()
    key = "builtin:execute"
    info = await target(client, key)
    url = f"{POLICIES}/{key}"
    saved = await client.put(
        url,
        json={"preapprove_tier3": True, "tool_fingerprint": info["tool_fingerprint"]},
        headers=await version(client),
    )
    assert saved.status_code == 200, saved.text

    async def decision(resume: bool) -> str:
        run = await _run(db, conversation.id, agent.id)
        pinned = await _pin(run, conversation.id, agent.id, resume)
        return decide(
            ToolRef(key, "execute"),
            ToolRiskLevel.CODE_EXECUTION,
            "chat",
            settings=None,
            company=pinned,
        ).kind

    assert await decision(False) == "auto"
    assert await decision(True) == "auto"
    revoked = await client.put(url, json={"preapprove_tier3": False}, headers=await version(client))
    assert revoked.status_code == 200
    assert await decision(True) == "ask"


async def test_other_tenant_tiers_are_unavailable_and_unchanged(
    client: AsyncClient, db: AsyncSession
) -> None:
    from tests.test_tool_policies import _foreign_server

    await make_admin(db)
    _, mcp, tool = await _foreign_server(db)
    for key in (f"tool:{tool.id}", f"mcp:{mcp.id}"):
        denied = await client.put(
            f"{TIERS}/{key}", json={"risk_tier": 3}, headers=await version(client)
        )
        assert denied.status_code == 404, denied.text
        assert await current_tier(db, TEST_TENANT_ID, key) is None
    await db.refresh(tool)
    await db.refresh(mcp)
    assert tool.risk_tier is None and mcp.risk_tier is None


@pytest.mark.parametrize("bad", [-1, 4, "2", False])
async def test_only_an_integer_tier_in_range_is_accepted(
    client: AsyncClient, db: AsyncSession, bad: Any
) -> None:
    await make_admin(db)
    tool = await add_tool(db)
    result = await client.put(
        f"{TIERS}/tool:{tool.id}",
        headers=await version(client),
        json={"risk_tier": bad},
    )
    assert result.status_code == 422
    await db.refresh(tool)
    assert tool.risk_tier is None


async def test_preapproval_is_not_added_to_an_older_policy_or_inherited_if_tier_is_raised(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    await make_admin(db)
    server, tool = await add_server(db, name="sync")
    key = f"mcp:{tool.id}"
    for resource in (f"mcp_server:{server.id}", key):
        saved = await client.put(
            f"{POLICIES}/{resource}",
            headers=await version(client),
            json={"allowed_modes": ["never"]},
        )
        assert saved.status_code == 200
    before = await current_approval(db, TEST_TENANT_ID, key)
    assert before and before.info.effective_tier == 2 and not before.requires_approval
    raised = await client.put(
        f"{TIERS}/{key}",
        headers=await version(client),
        json={"risk_tier": 3},
    )
    assert raised.status_code == 200, raised.text
    after = await current_approval(db, TEST_TENANT_ID, key)
    assert after and after.info.effective_tier == 3 and after.requires_approval
    assert not after.preapproved


async def test_lowering_and_raising_again_needs_a_new_preapproval(
    db: AsyncSession,
    client: AsyncClient,
) -> None:
    await make_admin(db)
    tool = await add_tool(db, name="sync")
    key = f"tool:{tool.id}"
    endpoint = f"{TIERS}/{key}"

    async def change(tier: int | None) -> dict[str, Any]:
        current = await target(client, key)
        result = await client.put(
            endpoint,
            json={"risk_tier": tier, "tool_fingerprint": current["tool_fingerprint"]},
            headers=await version(client),
        )
        assert result.status_code == 200, result.text
        return result.json()

    elevated = await change(3)
    saved = await client.put(
        f"{POLICIES}/{key}",
        json={
            "enabled": True,
            "preapprove_tier3": True,
            "tool_fingerprint": elevated["tool_fingerprint"],
        },
        headers=await version(client),
    )
    assert saved.status_code == 200
    fresh = await current_approval(db, TEST_TENANT_ID, key)
    assert fresh and fresh.preapproved and not fresh.requires_approval
    reset = await change(None)
    assert reset["effective_tier"] == 2
    [ordinary] = (await client.get(POLICIES)).json()["policies"]
    assert ordinary["enabled"] and not ordinary["preapprove_tier3"]
    await change(3)
    again = await current_approval(db, TEST_TENANT_ID, key)
    assert again and not again.preapproved and again.requires_approval
    history = await actions(key)
    changes = [event for event in history if event.action == "tool.risk_tier_updated"]
    assert [
        (
            (event.event_metadata or {})["before"]["effective_tier"],
            (event.event_metadata or {})["after"]["effective_tier"],
        )
        for event in changes
    ] == [
        (2, 3),
        (3, 2),
        (2, 3),
    ]
    updates = [event for event in history if event.action == "resource_policy.updated"]
    assert [(e.event_metadata or {})["after"]["preapprove_tier3"] for e in updates] == [True, False]


async def test_company_and_detail_edits_share_one_version(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    row = await add_tool(db)
    detail = f"/api/tools/{row.id}"
    key = f"tool:{row.id}"
    admin = f"{TIERS}/{key}"
    listing = await client.get(f"{POLICIES}/targets")
    assert listing.status_code == 200, listing.text
    tag = listing.headers["etag"]
    assert tag == (await client.get(detail)).headers["etag"]
    old = {"If-Match": tag}
    target = next(item for item in listing.json() if item["key"] == key)
    lower = {"risk_tier": 1, "tool_fingerprint": target["tool_fingerprint"]}
    missing = await client.put(admin, json=lower)
    assert missing.status_code == 409, missing.text
    assert missing.json()["error"]["code"] == "stale_version"
    saved = await client.put(admin, headers=old, json=lower)
    assert saved.status_code == 200, saved.text
    assert saved.headers["etag"] != tag
    fresh = {"If-Match": saved.headers["etag"]}
    assert fresh == await version(client)
    for endpoint in (admin, f"{detail}/risk-tier"):
        stale = await client.put(endpoint, json={"risk_tier": 3}, headers=old)
        assert stale.status_code == 409, stale.text
        assert stale.json()["error"]["code"] == "stale_version"
    assert (await client.get(detail)).json()["effective_tier"] == 1
    restored = await client.put(f"{detail}/risk-tier", headers=fresh, json={"risk_tier": None})
    assert restored.status_code == 200, restored.text
    assert restored.json()["effective_tier"] == 2
    assert restored.headers["etag"] != saved.headers["etag"]
    stale = await client.put(admin, headers=fresh, json=lower)
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "stale_version"
    edits = [e for e in await actions(key) if e.action == "tool.risk_tier_updated"]
    assert [(e.event_metadata or {})["after"]["effective_tier"] for e in edits] == [1, 2]


async def test_an_unchanged_tier_uses_the_reviewed_version_without_fabricating_an_edit(
    client: AsyncClient, db: AsyncSession
) -> None:
    tool = await add_tool(db)
    key = f"tool:{tool.id}"
    path = f"/api/tools/{tool.id}/risk-tier"
    reviewed = await version(client)
    unchanged = await client.put(path, headers=reviewed, json={"risk_tier": None})
    assert unchanged.status_code == 200, unchanged.text
    assert unchanged.json()["risk_tier"] is None
    assert unchanged.headers["etag"] != reviewed["If-Match"]
    duplicate = await client.put(path, headers=reviewed, json={"risk_tier": 3})
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["error"]["code"] == "stale_version"
    assert not [e for e in await actions(key) if e.action == "tool.risk_tier_updated"]
    info = await current_tier(db, TEST_TENANT_ID, key)
    assert info and info.risk_tier is None


async def test_revoking_preapproval_keeps_the_reviewed_per_user_limit(
    db: AsyncSession,
    client: AsyncClient,
) -> None:
    await make_admin(db)
    _, tool = await add_server(db, name="delete")
    key = f"mcp:{tool.id}"
    path = f"{POLICIES}/{key}"
    fingerprint = (await target(client, key))["tool_fingerprint"]
    allow = {"preapprove_tier3": True, "tool_fingerprint": fingerprint, "max_calls_per_minute": 1}
    reviewed = await version(client)
    saved = await client.put(path, headers=reviewed, json=allow)
    assert saved.status_code == 200, saved.text
    policy = saved.json()["policy"]
    assert policy["preapprove_tier3"] and policy["max_calls_per_minute"] == 1
    assert saved.json()["warnings"] == []

    before = await version(client)
    revoked = await client.put(
        path, headers=before, json={"preapprove_tier3": False, "max_calls_per_minute": 1}
    )
    assert revoked.status_code == 200, revoked.text
    assert not revoked.json()["policy"]["preapprove_tier3"]
    stale = await client.put(path, headers=before, json=allow)
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "stale_version")
    [current] = (await client.get(POLICIES)).json()["policies"]
    assert current["max_calls_per_minute"] == 1 and not current["preapprove_tier3"]
    decision = await current_approval(db, TEST_TENANT_ID, key)
    assert decision and not decision.preapproved and decision.requires_approval
    created, changed = [
        event.event_metadata
        for event in await actions(key)
        if event.action == "resource_policy.updated"
    ]
    assert created and changed
    assert created["after"]["preapprove_tier3"] and changed["before"]["preapprove_tier3"]
    assert not changed["after"]["preapprove_tier3"]
    assert (
        changed["before"]["max_calls_per_minute"] == changed["after"]["max_calls_per_minute"] == 1
    )


async def test_downward_tier_and_preapproval_need_current_fingerprints_before_any_change(
    db: AsyncSession,
    client: AsyncClient,
) -> None:
    await make_admin(db)
    _, tool = await add_server(db, name="delete")
    key = f"mcp:{tool.id}"
    tag = await version(client)
    for path, payload in (
        (f"{TIERS}/{key}", {"risk_tier": 0}),
        (f"{POLICIES}/{key}", {"preapprove_tier3": True}),
    ):
        refused = await client.put(path, headers=tag, json=payload)
        assert (refused.status_code, refused.json()["error"]["code"]) == (
            409,
            "stale_tool_fingerprint",
        )
        assert await version(client) == tag
        assert not await actions(key)
    original = await target(client, key)
    assert original["effective_tier"] == 3 and original["risk_tier"] is None
    lowered = await client.put(
        f"{TIERS}/{key}",
        headers=tag,
        json={"risk_tier": 0, "tool_fingerprint": original["tool_fingerprint"]},
    )
    assert lowered.status_code == 200, lowered.text
    assert lowered.json()["effective_tier"] == 0
    invalid = await client.put(
        f"{POLICIES}/{key}",
        headers=await version(client),
        json={"preapprove_tier3": True, "tool_fingerprint": original["tool_fingerprint"]},
    )
    assert invalid.status_code == 422, invalid.text
    assert not (await client.get(POLICIES)).json()["policies"]
