"""Saving an agent someone else owns: what an editor may change, and what a save keeps."""

from __future__ import annotations

import json
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.assistant.tools.write_tools import build_write_tools
from app.agent_runtime.runtime_policy import ToolApprovalPolicyV1
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.audit_event import AuditEvent
from app.models.skill_execution import ApprovalOverride
from app.models.tool import AgentToolLink
from tests.authz.d04_support import (
    OTHER_ORG_ID,
    OTHER_USER_ID,
    add_server,
    add_tool,
    grant_to_me,
    seed_scope,
)
from tests.authz.e01_support import add_agent, add_credential, add_member, add_skill
from tests.authz.shared_agent_support import (
    EDITOR,
    LINKS,
    VIEWER,
    Access,
    SharedAgent,
    access,
    linked_agent,
    links_of,
    run_decisions,
    screen_request,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession

FACTORY = "app.agent_runtime.assistant.tools.write_tools.async_session_factory"
PROTECTED = {
    "identity_mode": "fixed",
    "runtime_policy": {
        "version": 1,
        "tool_approval": {"tools": {"write_file": {"mode": "always"}}},
    },
    "model_params": {"recursion_limit": 40},
    "middleware_configs": [
        {"type": "human_in_the_loop", "params": {"interrupt_on": {"send": True}}},
        {"type": "pii", "params": {"pii_type": "email", "strategy": "block"}},
        {"type": "model_call_limit", "params": {"run_limit": 5, "exit_behavior": "end"}},
        {"type": "tool_call_limit", "params": {"run_limit": 5, "exit_behavior": "continue"}},
        {"type": "tool_retry", "params": {"max_retries": 2}},
    ],
}


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, legacy_skill_policy: bool) -> None:
    await seed_scope(db)


@pytest.fixture
def use(test_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Access:
    return access(test_app, monkeypatch)


@pytest.fixture
async def shared(db: AsyncSession) -> SharedAgent:
    """Another member's agent with their own links and every setting that protects them."""
    found = await linked_agent(db, owner=OTHER_USER_ID, links=OTHER_USER_ID)
    for name, value in PROTECTED.items():
        setattr(found.agent, name, value)
    credential = await add_credential(db, owner=OTHER_USER_ID, definition_key="openai")
    found.agent.llm_credential_id = credential.id
    await db.commit()
    return found


async def _get(client: AsyncClient, agent: Agent) -> dict:
    response = await client.get(f"/api/agents/{agent.id}")
    assert response.status_code == 200, response.text
    return response.json()


async def _stored(agent_id: UUID) -> Agent:
    async with TestSession() as db:
        row = await db.get(Agent, agent_id)
        assert row is not None
        return row


async def _asks(agent_id: UUID) -> dict[str, object]:
    async with TestSession() as db:
        row = await db.scalar(select(ApprovalOverride).where(ApprovalOverride.agent_id == agent_id))
        return dict(row.changes) if row else {}


async def test_an_editor_saves_what_the_screen_sends(
    client: AsyncClient, use: Access, shared: SharedAgent
) -> None:
    use(shared.agent, *EDITOR)
    before = await links_of(shared.agent.id)
    body = await _get(client, shared.agent)
    assert body["hidden_links"] == {} and body["shared_link_ids"] == []
    saved = await client.put(
        f"/api/agents/{shared.agent.id}",
        json=screen_request(body, name="New name", system_prompt="new prompt"),
    )
    assert saved.status_code == 200, saved.text
    row = await _stored(shared.agent.id)
    assert (row.name, row.system_prompt, row.user_id) == ("New name", "new prompt", OTHER_USER_ID)
    assert row.llm_credential_id == shared.agent.llm_credential_id
    assert {name: getattr(row, name) for name in ("identity_mode", "middleware_configs")} == {
        name: PROTECTED[name] for name in ("identity_mode", "middleware_configs")
    }
    assert await links_of(shared.agent.id) == before
    async with TestSession() as db:
        event = await db.scalar(select(AuditEvent).where(AuditEvent.action == "agent.update"))
    assert event is not None
    assert (event.actor_user_id, event.owner_user_id) == (TEST_USER_ID, OTHER_USER_ID)


CHANGES = {
    "model_connection": {"llm_credential_id": None},
    "identity_mode": {"identity_mode": "per_user"},
    "tool_approval": {
        "runtime_policy": {"version": 1, "tool_approval": {"paths": {"trigger": "auto"}}}
    },
    "reference": {
        "runtime_policy": {
            **PROTECTED["runtime_policy"],  # type: ignore[dict-item]
            "reference": {"conversation_messages": True},
        }
    },
    "recursion_limit": {"model_params": {"recursion_limit": 200}},
    **{
        kind: {
            "middleware_configs": [
                one
                for one in PROTECTED["middleware_configs"]
                if one["type"] != kind  # type: ignore[index]
            ]
        }
        for kind in ("human_in_the_loop", "pii", "model_call_limit", "tool_call_limit")
    },
}


@pytest.mark.parametrize("setting", CHANGES)
async def test_only_the_owner_changes_a_setting_that_protects_them(
    client: AsyncClient, use: Access, shared: SharedAgent, setting: str
) -> None:
    use(shared.agent, *EDITOR)
    body = await _get(client, shared.agent)
    assert setting in body["owner_only_settings"]
    refused = await client.put(
        f"/api/agents/{shared.agent.id}",
        json=screen_request(body, name="New name", **CHANGES[setting]),
    )
    assert refused.status_code == 403, refused.text
    error = refused.json()["error"]
    assert (error["code"], error["details"]) == ("owner_only_settings", {"settings": [setting]})
    row = await _stored(shared.agent.id)
    assert row.name == shared.agent.name
    assert row.middleware_configs == PROTECTED["middleware_configs"]


async def test_an_editor_may_change_the_other_middlewares(
    client: AsyncClient, use: Access, shared: SharedAgent
) -> None:
    use(shared.agent, *EDITOR)
    kept = [one for one in PROTECTED["middleware_configs"] if one["type"] != "tool_retry"]  # type: ignore[index]
    saved = await client.put(
        f"/api/agents/{shared.agent.id}", json={"middleware_configs": [*reversed(kept)]}
    )
    assert saved.status_code == 200, saved.text


@pytest.mark.parametrize(("permissions", "status"), [(VIEWER, 403), (("can_run",), 403), ((), 404)])
async def test_people_who_may_not_edit_are_refused(
    client: AsyncClient,
    use: Access,
    shared: SharedAgent,
    permissions: tuple[str, ...],
    status: int,
) -> None:
    use(shared.agent, *permissions)
    refused = await client.put(f"/api/agents/{shared.agent.id}", json={"name": "New name"})
    assert refused.status_code == status
    assert (await _stored(shared.agent.id)).name == shared.agent.name


async def test_an_editor_whose_share_was_taken_back_cannot_save_an_open_screen(
    client: AsyncClient, use: Access, shared: SharedAgent
) -> None:
    use(shared.agent, *EDITOR)
    body = await _get(client, shared.agent)
    use(shared.agent)
    refused = await client.put(f"/api/agents/{shared.agent.id}", json=screen_request(body))
    assert refused.status_code == 404


async def test_another_organizations_agent_is_not_found(
    client: AsyncClient, db: AsyncSession, use: Access
) -> None:
    agent = await add_agent(db, owner=OTHER_USER_ID)
    agent.org_id = OTHER_ORG_ID
    await db.commit()
    use(agent, *EDITOR)
    refused = await client.put(f"/api/agents/{agent.id}", json={"name": "New name"})
    assert refused.status_code == 404


async def test_an_editor_adds_only_what_they_may_use(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    mine = await add_tool(db, name="mine")
    foreign = await add_tool(db, owner=OTHER_USER_ID, name="foreign")
    use(shared.agent, *EDITOR, also=(("can_use", f"tool:{mine.id}"),))
    body = await _get(client, shared.agent)
    linked = [row["id"] for row in body["tools"]]
    refused = await client.put(
        f"/api/agents/{shared.agent.id}", json={"tool_ids": [*linked, str(foreign.id)]}
    )
    assert refused.status_code == 400, refused.text
    saved = await client.put(
        f"/api/agents/{shared.agent.id}", json={"tool_ids": [*linked, str(mine.id)]}
    )
    assert saved.status_code == 200, saved.text
    assert {row["name"] for row in saved.json()["tools"]} == {"private-tool", "mine"}
    assert (mine.id, TEST_USER_ID, False) in (await links_of(shared.agent.id))["tool_ids"]


async def test_what_an_editor_adds_asks_first(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    tool = await add_tool(db, name="mine")
    server, mcp = await add_server(db, name="mine")
    skill = await add_skill(db, owner=TEST_USER_ID, slug="mine")
    never = {"mode": "never"}
    tool.approval_default, skill.approval_default, server.approval_default = never, never, never
    owners = await add_tool(db, owner=OTHER_USER_ID, name="owners")
    owners.approval_default = never
    await grant_to_me(db, "tool", owners.id)
    await db.commit()
    use(
        shared.agent,
        *EDITOR,
        also=(
            ("can_use", f"tool:{tool.id}"),
            ("can_use", f"tool:{owners.id}"),
            ("can_use", f"skill:{skill.id}"),
            ("can_invoke", f"mcp_tool:{mcp.id}"),
        ),
        delegated=(f"tool:{tool.id}", f"mcp_server:{server.id}", f"skill:{skill.id}"),
    )
    body = await _get(client, shared.agent)
    request = screen_request(body)
    for name, added in {
        "tool_ids": [tool.id, owners.id],
        "mcp_tool_ids": [mcp.id],
        "skill_ids": [skill.id],
    }.items():
        request[name] = [*request[name], *(str(rid) for rid in added)]  # type: ignore[misc]
    saved = await client.put(f"/api/agents/{shared.agent.id}", json=request)
    assert saved.status_code == 200, saved.text
    asking = {f"tool:{tool.id}", f"mcp:{mcp.id}", f"skill:{skill.id}"}
    held = await run_decisions(shared.agent.id, None)
    assert {key for key, kind in held.items() if key in asking and kind == "ask"} == asking
    assert held[f"tool:{owners.id}"] == "auto"
    never_asks = ToolApprovalPolicyV1.model_validate(
        {"tools": {key: {"mode": "never"} for key in asking}}
    )
    lifted = await run_decisions(shared.agent.id, never_asks)
    assert lifted[f"tool:{tool.id}"] == "auto"
    assert lifted[f"mcp:{mcp.id}"] == "auto"
    assert lifted[f"skill:{skill.id}"] == "ask"
    assert await _asks(shared.agent.id) == {}
    table = await client.get(f"/api/agents/{shared.agent.id}/tool-approval")
    assert table.status_code == 200, table.text
    asked = {row["key"]: {cell["kind"] for cell in row["cells"]} for row in table.json()["tools"]}
    assert asked[f"tool:{tool.id}"] == {"ask"}


async def test_links_the_viewer_cannot_see_are_counted_and_kept(
    client: AsyncClient, db: AsyncSession, use: Access
) -> None:
    found = await linked_agent(db, owner=TEST_USER_ID, links=OTHER_USER_ID)
    mine = await add_tool(db, name="mine")
    use(found.agent, *EDITOR, also=(("can_use", f"tool:{mine.id}"),))
    before = await links_of(found.agent.id)
    body = await _get(client, found.agent)
    assert body["hidden_links"] == {"tool": 1, "mcp_tool": 1, "skill": 1, "agent": 1}
    assert body["owner_only_settings"] == []
    assert "private-" not in json.dumps(body)
    changes: tuple[dict[str, object], ...] = (
        {"name": "New name"},
        {"tool_ids": [str(mine.id)], "required_link_ids": [str(mine.id)]},
        {"tool_ids": [], "required_link_ids": []},
    )
    for change in changes:
        saved = await client.put(
            f"/api/agents/{found.agent.id}", json=screen_request(body, **change)
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        after = await links_of(found.agent.id)
        for name in LINKS:
            assert before[name][0] in after[name]
    assert (await links_of(found.agent.id)) == before


async def _hidden_links(db: AsyncSession, agent: Agent) -> tuple[UUID, UUID]:
    third = uuid4()
    await add_member(db, third)
    tool = await add_tool(db, owner=third, name="secret-tool")
    child = await add_agent(db, owner=third)
    kept = {"delegated_by": agent.user_id, "required": True}
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id, **kept))
    db.add(AgentSubAgentLink(parent_agent_id=agent.id, sub_agent_id=child.id, **kept))
    await db.commit()
    return tool.id, child.id


@pytest.mark.parametrize("owner", [TEST_USER_ID, OTHER_USER_ID], ids=["owner", "editor"])
async def test_a_link_that_becomes_visible_before_the_save_stays(
    client: AsyncClient, db: AsyncSession, use: Access, owner: UUID
) -> None:
    found = await linked_agent(db, owner=owner, links=owner)
    tool, _ = await _hidden_links(db, found.agent)
    use(found.agent, *EDITOR)
    body = await _get(client, found.agent)
    assert body["hidden_links"] == {"tool": 1, "agent": 1}
    before = await links_of(found.agent.id)
    await grant_to_me(db, "tool", tool)
    await db.commit()
    use(found.agent, *EDITOR, also=(("can_use", f"tool:{tool}"),))
    saved = await client.put(
        f"/api/agents/{found.agent.id}", json=screen_request(body, name="New name")
    )
    assert saved.status_code == 200, saved.text
    assert await links_of(found.agent.id) == before
    seen = saved.json()
    assert str(tool) in {row["id"] for row in seen["tools"]}
    less = [row["id"] for row in seen["tools"] if row["id"] != str(tool)]
    removed = await client.put(
        f"/api/agents/{found.agent.id}", json=screen_request(seen, tool_ids=less)
    )
    assert removed.status_code == 200, removed.text
    assert tool not in {row[0] for row in (await links_of(found.agent.id))["tool_ids"]}


async def test_settings_of_hidden_links_are_kept_and_never_named(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    tool, child = await _hidden_links(db, shared.agent)
    policy = {
        "version": 1,
        "tool_approval": {"tools": {f"tool:{tool}": {"mode": "always"}}},
        "async_subagents": {
            "agents": {
                str(child): {"notify_parent": False},
                str(shared.ids["sub_agent_ids"]): {"notify_parent": False},
            }
        },
    }
    shared.agent.runtime_policy = policy
    await db.commit()
    use(shared.agent, *EDITOR)
    body = await _get(client, shared.agent)
    listed = await client.get("/api/agents")
    for text in (json.dumps(body), listed.text):
        assert str(tool) not in text and str(child) not in text
    assert set(body["runtime_policy"]["async_subagents"]["agents"]) == {
        str(shared.ids["sub_agent_ids"])
    }
    url = f"/api/agents/{shared.agent.id}"
    for request in (screen_request(body), screen_request(body, runtime_policy=None)):
        saved = await client.put(url, json=request)
        assert saved.status_code == 200, saved.text
        stored = (await _stored(shared.agent.id)).runtime_policy
        assert stored is not None
        assert stored["tool_approval"]["tools"] == policy["tool_approval"]["tools"]  # type: ignore[index]
        assert str(child) in stored["async_subagents"]["agents"]
    assert set(stored["async_subagents"]["agents"]) == {str(child)}


async def test_previews_leave_out_what_the_viewer_cannot_see(
    client: AsyncClient,
    db: AsyncSession,
    use: Access,
    shared: SharedAgent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.config.settings.tool_manifest_prompt_enabled", True)
    tool, child = await _hidden_links(db, shared.agent)
    await db.execute(
        delete(AgentSubAgentLink).where(
            AgentSubAgentLink.sub_agent_id == shared.ids["sub_agent_ids"]
        )
    )
    await db.commit()
    use(
        shared.agent,
        *EDITOR,
        owner=(("can_use", f"llm_model:{shared.agent.model_id}"),),
        delegated=(
            f"tool:{tool}",
            f"tool:{shared.ids['tool_ids']}",
            f"mcp_server:{shared.ids['server']}",
            f"skill:{shared.ids['skill_ids']}",
        ),
    )
    draft = {"agent_id": str(shared.agent.id), "draft": {}, "context": {"entry": "chat"}}
    for answer in (
        await client.get(f"/api/agents/{shared.agent.id}/tool-manifest-preview"),
        await client.post("/api/agents/prompt-preview", json=draft),
    ):
        assert answer.status_code == 200, answer.text
        for secret in ("secret-tool", str(tool), str(child)):
            assert secret not in answer.text
    assert answer.json()["excluded"].count({"reason": "hidden"}) == 1


async def test_a_shared_link_is_shown_as_shared_and_can_be_let_go(
    client: AsyncClient, db: AsyncSession, use: Access
) -> None:
    found = await linked_agent(db, owner=TEST_USER_ID, links=OTHER_USER_ID)
    ids = found.ids
    for kind, name in (("tool", "tool_ids"), ("mcp_server", "server"), ("skill", "skill_ids")):
        await grant_to_me(db, kind, ids[name])
    await grant_to_me(db, "agent", ids["sub_agent_ids"])
    use(
        found.agent,
        *EDITOR,
        also=(
            ("can_use", f"tool:{ids['tool_ids']}"),
            ("can_invoke", f"mcp_tool:{ids['mcp_tool_ids']}"),
            ("can_use", f"skill:{ids['skill_ids']}"),
            ("can_run", f"agent:{ids['sub_agent_ids']}"),
        ),
    )
    before = await links_of(found.agent.id)
    body = await _get(client, found.agent)
    assert body["hidden_links"] == {}
    assert set(body["shared_link_ids"]) == {str(ids[name]) for name in LINKS}
    renamed = await client.put(
        f"/api/agents/{found.agent.id}", json=screen_request(body, name="New name")
    )
    assert renamed.status_code == 200, renamed.text
    assert await links_of(found.agent.id) == before
    emptied = await client.put(
        f"/api/agents/{found.agent.id}",
        json=screen_request(body, **{name: [] for name in LINKS}, required_link_ids=[]),
    )
    assert emptied.status_code == 200, emptied.text
    assert await links_of(found.agent.id) == {name: [] for name in LINKS}


async def test_only_the_owner_lets_go_of_hidden_links(
    client: AsyncClient, db: AsyncSession, use: Access
) -> None:
    found = await linked_agent(db, owner=TEST_USER_ID, links=OTHER_USER_ID)
    use(found.agent, *EDITOR)
    saved = await client.put(f"/api/agents/{found.agent.id}", json={"remove_hidden_links": True})
    assert saved.status_code == 200, saved.text
    assert saved.json()["hidden_links"] == {}
    assert await links_of(found.agent.id) == {name: [] for name in LINKS}
    other = await linked_agent(db, owner=OTHER_USER_ID, links=OTHER_USER_ID)
    use(other.agent, *EDITOR)
    refused = await client.put(f"/api/agents/{other.agent.id}", json={"remove_hidden_links": True})
    assert refused.status_code == 403
    assert refused.json()["error"]["details"] == {"settings": ["hidden_links"]}


async def test_a_save_over_someone_elses_newer_save_is_refused(
    client: AsyncClient, use: Access, shared: SharedAgent
) -> None:
    use(shared.agent, *EDITOR)
    body = await _get(client, shared.agent)
    version = {"If-Match": f'"{body["updated_at"]}"'}
    url = f"/api/agents/{shared.agent.id}"
    first = await client.put(url, json=screen_request(body, name="First"), headers=version)
    assert first.status_code == 200, first.text
    second = await client.put(url, json=screen_request(body, name="Second"), headers=version)
    assert second.status_code == 409 and second.json()["error"]["code"] == "stale_version"
    assert (await _stored(shared.agent.id)).name == "First"


async def test_an_editors_favorite_is_their_own(
    client: AsyncClient, use: Access, shared: SharedAgent
) -> None:
    use(shared.agent, *EDITOR)
    before = await _stored(shared.agent.id)
    saved = await client.put(f"/api/agents/{shared.agent.id}", json={"is_favorite": True})
    assert saved.status_code == 200 and saved.json()["is_favorite"] is True
    stored = await _stored(shared.agent.id)
    assert (stored.is_favorite, stored.updated_at) == (False, before.updated_at)


async def test_the_approval_table_hides_what_the_editor_cannot_see(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    third = uuid4()
    await add_member(db, third)
    secret = await add_tool(db, owner=third, name="secret-tool")
    db.add(AgentToolLink(agent_id=shared.agent.id, tool_id=secret.id, delegated_by=OTHER_USER_ID))
    await db.commit()
    use(shared.agent, *EDITOR, delegated=(f"tool:{secret.id}",))
    url = f"/api/agents/{shared.agent.id}/tool-approval"
    table = await client.get(url)
    assert table.status_code == 200, table.text
    keys = {row["key"] for row in table.json()["tools"]}
    assert f"tool:{shared.ids['tool_ids']}" in keys
    assert str(secret.id) not in table.text and "secret-tool" not in table.text
    refused = await client.patch(
        url,
        json={"changes": [{"key": f"tool:{shared.ids['tool_ids']}", "mode": "never"}]},
        headers={"If-Match": f'"{table.json()["revision"]}"'},
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["details"] == {"settings": ["tool_approval"]}
    assert await _asks(shared.agent.id) == {}


async def test_the_owner_sees_and_lifts_what_asks_first(
    client: AsyncClient, db: AsyncSession, use: Access
) -> None:
    found = await linked_agent(db, owner=TEST_USER_ID, links=OTHER_USER_ID)
    ids = found.ids
    await grant_to_me(db, "tool", ids["tool_ids"])
    db.add(
        ApprovalOverride(
            agent_id=found.agent.id,
            org_id=found.agent.org_id,
            tenant_id=found.agent.tenant_id,
            revision=1,
            changes={f"tool:{ids['tool_ids']}": {"mode": "always"}},
        )
    )
    await db.commit()
    use(
        found.agent,
        *EDITOR,
        also=(("can_use", f"tool:{ids['tool_ids']}"),),
        delegated=(
            f"tool:{ids['tool_ids']}",
            f"mcp_server:{ids['server']}",
            f"skill:{ids['skill_ids']}",
        ),
    )
    url = f"/api/agents/{found.agent.id}/tool-approval"
    table = await client.get(url)
    assert table.status_code == 200, table.text
    assert f"tool:{ids['tool_ids']}" in {row["key"] for row in table.json()["tools"]}
    assert "private-skill" not in table.text and "private-server" not in table.text
    lifted = await client.patch(
        url,
        json={"changes": [{"key": f"tool:{ids['tool_ids']}", "mode": None}]},
        headers={"If-Match": f'"{table.json()["revision"]}"'},
    )
    assert lifted.status_code == 200, lifted.text
    assert "private-skill" not in lifted.text and "private-server" not in lifted.text
    assert not lifted.json()["settings"]


async def test_only_the_owner_changes_the_guardrails(
    client: AsyncClient, use: Access, shared: SharedAgent
) -> None:
    use(shared.agent, *EDITOR)
    url = f"/api/agents/{shared.agent.id}/guardrails"
    same = await client.put(url, json={"mode": "inherit"})
    assert same.status_code == 200, same.text
    refused = await client.put(url, json={"mode": "off"})
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["details"] == {"settings": ["guardrails"]}
    assert (await client.get(url)).json()["mode"] == "inherit"


def _tool(agent: Agent, name: str):
    tools = build_write_tools(None, agent.id, unit_context(TEST_USER_ID))  # type: ignore[arg-type]
    return next(tool for tool in tools if tool.name == name)


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("update_agent_identity_mode", {"identity_mode": "per_user"}),
        ("update_recursion_limit", {"limit": 100}),
        ("remove_middleware_from_agent", {"middleware_names": ["pii", "tool_retry"]}),
        (
            "update_middleware_config",
            {"middleware_name": "tool_call_limit", "params": {"run_limit": 50}},
        ),
    ],
)
async def test_the_assistant_keeps_the_owners_settings(
    use: Access, shared: SharedAgent, name: str, args: dict[str, object]
) -> None:
    use(shared.agent, *EDITOR)
    with patch(FACTORY, TestSession):
        answer = await _tool(shared.agent, name).ainvoke(args)
        assert "소유자만 바꿀 수 있는 설정" in answer
        retry = {"middleware_name": "tool_retry", "params": {"max_retries": 3}}
        assert "변경 완료" in await _tool(shared.agent, "update_middleware_config").ainvoke(retry)
    row = await _stored(shared.agent.id)
    assert (row.identity_mode, row.model_params) == ("fixed", {"recursion_limit": 40})
    assert row.middleware_configs is not None
    assert row.middleware_configs[:-1] == PROTECTED["middleware_configs"][:-1]  # type: ignore[index]


async def test_what_the_assistant_adds_for_an_editor_asks_first(
    db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    tool = await add_tool(db, name="mine")
    server, mcp = await add_server(db, name="mine")
    skill = await add_skill(db, owner=TEST_USER_ID, slug="mine")
    never = {"mode": "never"}
    tool.approval_default, server.approval_default, skill.approval_default = never, never, never
    await db.commit()
    use(
        shared.agent,
        *EDITOR,
        also=(
            ("can_use", f"tool:{tool.id}"),
            ("can_use", f"skill:{skill.id}"),
            ("can_invoke", f"mcp_tool:{mcp.id}"),
        ),
    )
    with patch(FACTORY, TestSession):
        add_mcp = _tool(shared.agent, "add_mcp_tool_to_agent")
        assert "추가 완료" in await add_mcp.ainvoke({"mcp_tool_names": [mcp.name]})
        add_skill_to = _tool(shared.agent, "add_skill_to_agent")
        assert "추가 완료" in await add_skill_to.ainvoke({"skill_names": ["mine"]})
        add = _tool(shared.agent, "add_tool_to_agent")
        assert "도구 추가 완료" in await add.ainvoke({"tool_names": ["mine"]})
        assert "이미 추가" in await add.ainvoke({"tool_names": ["mine"]})
    held = await run_decisions(shared.agent.id, None)
    for key in (f"tool:{tool.id}", f"mcp:{mcp.id}", f"skill:{skill.id}"):
        assert held[key] == "ask"


async def test_the_assistant_does_not_undo_a_setting_saved_meanwhile(
    use: Access, shared: SharedAgent
) -> None:
    from app.agent_runtime.assistant.tools.write_tools import agent_config

    use(shared.agent, *EDITOR)
    stricter = [{"type": "pii", "params": {"pii_type": "ip", "strategy": "block"}}]
    read = agent_config.get_agent_with_session

    async def read_then_owner_saves(*args):
        agent = await read(*args)
        async with TestSession() as owner:
            row = await owner.get_one(Agent, shared.agent.id)
            row.middleware_configs = [*(row.middleware_configs or []), *stricter]
            await owner.commit()
        return agent

    with (
        patch(FACTORY, TestSession),
        patch.object(agent_config, "get_agent_with_session", read_then_owner_saves),
    ):
        answer = await _tool(shared.agent, "update_middleware_config").ainvoke(
            {"middleware_name": "tool_retry", "params": {"max_retries": 3}}
        )
    assert "다시 시도" in answer
    row = await _stored(shared.agent.id)
    assert row.middleware_configs == [*PROTECTED["middleware_configs"], *stricter]  # type: ignore[misc]


async def test_the_owner_attaches_a_shared_agent_and_saves_again(
    client: AsyncClient, db: AsyncSession, use: Access
) -> None:
    agent, child = await add_agent(db), await add_agent(db, owner=OTHER_USER_ID)
    await grant_to_me(db, "agent", child.id)
    use(agent, *EDITOR, also=(("can_run", f"agent:{child.id}"),))
    for _ in range(2):
        saved = await client.put(f"/api/agents/{agent.id}", json={"sub_agent_ids": [str(child.id)]})
        assert saved.status_code == 200, saved.text
    assert await _asks(agent.id) == {}


async def test_without_enforcement_only_the_owner_saves(
    client: AsyncClient, db: AsyncSession, shared: SharedAgent
) -> None:
    refused = await client.put(f"/api/agents/{shared.agent.id}", json={"name": "New name"})
    assert refused.status_code == 404
    mine = await linked_agent(db, owner=TEST_USER_ID, links=TEST_USER_ID)
    body = await _get(client, mine.agent)
    assert not {"hidden_links", "shared_link_ids", "owner_only_settings"} & body.keys()
    saved = await client.put(
        f"/api/agents/{mine.agent.id}",
        json=screen_request(body, identity_mode="per_user", tool_ids=[]),
    )
    assert saved.status_code == 200, saved.text
    assert (await links_of(mine.agent.id))["tool_ids"] == []


async def test_editing_pins_keeps_an_invisible_pin_private(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    hidden, _ = await _hidden_links(db, shared.agent)
    link = await db.get_one(AgentToolLink, (shared.agent.id, hidden))
    link.pinned = True
    await db.commit()
    use(shared.agent, *EDITOR)
    body = await _get(client, shared.agent)
    assert str(hidden) not in json.dumps(body)
    url = f"/api/agents/{shared.agent.id}"
    saved = await client.put(url, json=screen_request(body, pinned_tool_ids=[]))
    assert saved.status_code == 200, saved.text
    assert str(hidden) not in saved.text
    await db.refresh(link)
    assert link.pinned
    refused = await client.put(url, json={"pinned_tool_ids": [str(hidden)]})
    assert refused.status_code == 400
    assert str(hidden) not in refused.text
