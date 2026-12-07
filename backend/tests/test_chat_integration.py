"""Greenfield chat-runtime regression tests.

These tests cover the M5 wiring contract:
- ``chat_service.get_agent_with_tools`` eager-loads everything the runtime
  needs (model, llm_credential, tool credentials, skills) without lazy IO.
- ``chat_service.build_tools_config`` decrypts each tool's credential.
- ``trigger_executor.execute_trigger`` uses the same prefetch path as the
  conversations router (closing the prior prefetch-skew bug).
- ``app.mcp.client.connect_and_list`` interpolates ``${credential.<field>}``
  placeholders via the new credentials interpolation module.
"""

from __future__ import annotations

from datetime import UTC as _FIXTURE_UTC
from datetime import datetime as _fixture_datetime
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_conversation_agent_id
from app.credentials import service as credential_service
from app.credentials.creation import CredentialCreation
from app.dependencies import CurrentUser
from app.exceptions import ValidationError
from app.mcp import client as mcp_client
from app.models.agent import Agent
from app.models.agent_trigger import AgentTrigger
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.model import Model
from app.models.tool import AgentToolLink, Tool
from app.models.user import User
from app.services import chat_service
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    create_test_credential,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID, TestSession

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _seed_user_and_model(db: AsyncSession) -> Model:
    db.add(User(id=TEST_USER_ID, email="ci@test", name="ci"))
    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
    db.add(model)
    await db.flush()
    await ensure_unit_scope(db, CurrentUser(id=TEST_USER_ID, email="ci@test", name="ci"))
    return model


# ---------------------------------------------------------------------------
# Scenario 1: agent + llm_credential + tool credential → tools_config has
# decrypted credential payload.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_build_tools_config_includes_decrypted_credentials(
    db: AsyncSession,
) -> None:
    model = await _seed_user_and_model(db)

    llm_cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="openai", name="agent llm", data={"api_key": "sk-llm-secret"}
        ),
        unit_context(TEST_USER_ID),
    )
    tool_cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="naver_search",
            name="naver creds",
            data={"client_id": "nv-id", "client_secret": "nv-secret"},
        ),
        unit_context(TEST_USER_ID),
    )

    agent = Agent(
        user_id=TEST_USER_ID,
        name="Integ Agent",
        system_prompt="hi",
        model_id=model.id,
        llm_credential_id=llm_cred.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()

    tool = Tool(
        user_id=TEST_USER_ID,
        name="Naver Blog",
        definition_key="naver_search_blog",
        parameters={"query": "moldy"},
        credential_id=tool_cred.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(tool)
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id))
    await db.commit()

    fetched = await chat_service.get_agent_with_tools(db, agent.id, unit_context(TEST_USER_ID))
    assert fetched is not None
    assert fetched.llm_credential is not None
    assert fetched.llm_credential.id == llm_cred.id
    assert len(fetched.tool_links) == 1
    assert fetched.tool_links[0].tool.credential is not None

    configs = await chat_service.build_tools_config(
        fetched, db=db, context=unit_context(TEST_USER_ID)
    )
    assert len(configs) == 1
    entry = configs[0]
    assert entry["definition_key"] == "naver_search_blog"
    assert entry["credentials"] == {"client_id": "nv-id", "client_secret": "nv-secret"}
    assert entry["credential_id"] == str(tool_cred.id)
    assert entry["org_id"] == str(TEST_ORG_ID)
    assert entry["scope_user_id"] == str(TEST_USER_ID)
    assert entry["parameters"] == {"query": "moldy"}


@pytest.mark.asyncio
async def test_build_tools_config_decrypts_shared_credential_once(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = await _seed_user_and_model(db)
    tool_cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="naver_search",
            name="naver creds",
            data={"client_id": "nv-id", "client_secret": "nv-secret"},
        ),
        unit_context(TEST_USER_ID),
    )

    agent = Agent(
        user_id=TEST_USER_ID,
        name="Shared Cred Agent",
        system_prompt="hi",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()

    for name, definition_key in [
        ("Naver Blog", "naver_search_blog"),
        ("Naver News", "naver_search_news"),
    ]:
        tool = Tool(
            user_id=TEST_USER_ID,
            name=name,
            definition_key=definition_key,
            parameters={"query": "moldy"},
            credential_id=tool_cred.id,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
        db.add(tool)
        await db.flush()
        db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id))
    await db.commit()

    decrypt_calls = 0

    async def fake_decrypt(_encrypted: str) -> dict[str, str]:
        nonlocal decrypt_calls
        decrypt_calls += 1
        return {"client_id": "nv-id", "client_secret": "nv-secret"}

    monkeypatch.setattr(credential_service, "decrypt_with_external", fake_decrypt)

    fetched = await chat_service.get_agent_with_tools(db, agent.id, unit_context(TEST_USER_ID))
    assert fetched is not None
    configs = await chat_service.build_tools_config(
        fetched, db=db, context=unit_context(TEST_USER_ID)
    )

    assert len(configs) == 2
    assert decrypt_calls == 1
    assert {entry["credential_id"] for entry in configs} == {str(tool_cred.id)}


@pytest.mark.asyncio
async def test_build_tools_config_injects_mcp_secret_header(
    db: AsyncSession,
) -> None:
    model = await _seed_user_and_model(db)
    mcp_cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_secret", name="groupware cookie", data={"secret": "SESSION=abc"}
        ),
        unit_context(TEST_USER_ID),
    )

    agent = Agent(
        user_id=TEST_USER_ID,
        name="MCP Agent",
        system_prompt="hi",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()

    server = McpServer(
        user_id=TEST_USER_ID,
        name="Example Gateway",
        transport="streamable_http",
        url="https://gateway.example.test/mcp",
        credential_id=mcp_cred.id,
        headers={},
        env_vars={},
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(server)
    await db.flush()

    mcp_tool = McpTool(
        server_id=server.id,
        name="get_budget",
        description="budget",
        input_schema={"type": "object"},
        enabled=True,
    )
    db.add(mcp_tool)
    await db.flush()
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id))
    await db.commit()

    fetched = await chat_service.get_agent_with_tools(db, agent.id, unit_context(TEST_USER_ID))
    assert fetched is not None

    configs = await chat_service.build_tools_config(
        fetched, db=db, context=unit_context(TEST_USER_ID)
    )
    assert len(configs) == 1
    entry = configs[0]
    assert entry["definition_key"] == "mcp"
    assert entry["mcp_transport_headers"] == {
        "X-Moldy-Credential": "SESSION=abc",
    }


@pytest.mark.asyncio
async def test_build_tools_config_blocks_mcp_credential_subject_mismatch(
    db: AsyncSession,
) -> None:
    model = await _seed_user_and_model(db)
    other_user = User(email="other@test", name="Other")
    db.add(other_user)
    await db.flush()
    mcp_cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_secret", name="other user secret", data={"secret": "SESSION=other"}
        ),
        unit_context(other_user.id),
    )

    agent = Agent(
        user_id=TEST_USER_ID,
        name="MCP Agent",
        system_prompt="hi",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()

    server = McpServer(
        user_id=TEST_USER_ID,
        name="Mismatched MCP",
        transport="streamable_http",
        url="https://gateway.example.test/mcp",
        credential_id=mcp_cred.id,
        headers={},
        env_vars={},
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(server)
    await db.flush()

    mcp_tool = McpTool(
        server_id=server.id,
        name="get_budget",
        description="budget",
        input_schema={"type": "object"},
        enabled=True,
    )
    db.add(mcp_tool)
    await db.flush()
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id))
    await db.commit()

    fetched = await chat_service.get_agent_with_tools(db, agent.id, unit_context(TEST_USER_ID))
    assert fetched is not None

    with pytest.raises(ValidationError) as exc:
        await chat_service.build_tools_config(fetched, db=db, context=unit_context(TEST_USER_ID))
    assert exc.value.code == "CREDENTIAL_SUBJECT_MISMATCH"


# ---------------------------------------------------------------------------
# Scenario 2: trigger executor uses the same prefetch helper, so the legacy
# prefetch-skew bug (chat router prefetch ≠ trigger prefetch) is closed.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trigger_executor_uses_chat_service_prefetch() -> None:
    async with TestSession() as db:
        model = await _seed_user_and_model(db)
        model.base_url = "https://trigger.example/v1"
        agent = Agent(
            user_id=TEST_USER_ID,
            name="Trig Agent",
            system_prompt="ok",
            model_id=model.id,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
        db.add(agent)
        await db.flush()

        trigger = AgentTrigger(
            agent_id=agent.id,
            user_id=TEST_USER_ID,
            trigger_type="interval",
            schedule_config={"interval_minutes": 10},
            input_message="run me",
            status="active",
            run_count=0,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
        db.add(trigger)
        await db.commit()
        trigger_id = trigger.id

    with (
        patch(
            "app.agent_runtime.trigger_executor.get_agent_with_tools_proxy",
            create=True,
        ),
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="ok",
        ) as invoke,
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
        patch(
            "app.services.chat_service.get_agent_with_tools",
            wraps=chat_service.get_agent_with_tools,
        ) as spy,
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    assert spy.call_count == 2
    # Lifecycle revalidation while creating the schedule conversation refreshes
    # the Agent row. The second eager load restores runtime relationships without
    # changing the persisted trigger owner/org/company scope.
    for call in spy.call_args_list:
        assert call.args[1] == agent.id
        assert call.args[2] == unit_context(TEST_USER_ID)
    invoke.assert_awaited_once()
    awaited = invoke.await_args
    assert awaited is not None
    cfg, messages = awaited.args
    assert cfg.provider == "openai"
    assert cfg.model_name == "gpt-4o"
    assert cfg.base_url == "https://trigger.example/v1"
    assert messages == [{"role": "user", "content": "run me"}]


# ---------------------------------------------------------------------------
# Scenario 2b: get_owned_conversation_with_agent (W3-out retrospective MED
# follow-up) — single join + agent runtime eager-load chain. SELECT 수가
# 기존 (get_conversation + get_agent_with_tools) 조합보다 정확히 1 적어야
# 한다. round-trip 절감의 정량 회귀 가드.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_owned_conv_with_agent_saves_one_roundtrip() -> None:
    from sqlalchemy import event

    from app.models.conversation import Conversation

    # Seed 는 fresh session 1개에서, 측정은 별도 fresh session 2개에서 — 같은
    # session 의 identity_map 캐시가 SELECT 를 우회해 카운트가 왜곡되는 것을
    # 차단한다.
    async with TestSession() as setup_db:
        model = await _seed_user_and_model(setup_db)
        agent = Agent(
            user_id=TEST_USER_ID,
            name="RT Agent",
            system_prompt="x",
            model_id=model.id,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
        setup_db.add(agent)
        await setup_db.flush()
        conv = Conversation(
            agent_id=agent.id,
            title="RT Conv",
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=agent.user_id,
            agent_name_snapshot=agent.name,
            last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
        )
        setup_db.add(conv)
        await setup_db.commit()
        conv_id = conv.id

    select_count_old = 0
    select_count_new = 0
    standalone_model_reads = []

    def _on_cursor_old(_conn, _cursor, statement: str, *_args: Any) -> None:
        nonlocal select_count_old
        sql = statement.lstrip().lower()
        if sql.startswith("select") and ("from conversations" in sql or "from agents" in sql):
            select_count_old += 1

    def _on_cursor_new(_conn, _cursor, statement: str, *_args: Any) -> None:
        nonlocal select_count_new
        sql = statement.lstrip().lower()
        if sql.startswith("select") and "from models" in sql:
            standalone_model_reads.append(statement)
        if sql.startswith("select") and ("from conversations" in sql or "from agents" in sql):
            select_count_new += 1

    async with TestSession() as old_db:
        engine = old_db.get_bind()
        event.listen(engine, "before_cursor_execute", _on_cursor_old)
        try:
            old_conv = await chat_service.get_conversation(
                old_db, conv_id, unit_context(TEST_USER_ID)
            )
            assert old_conv is not None
            old_agent = await chat_service.get_agent_with_tools(
                old_db, require_conversation_agent_id(old_conv), unit_context(TEST_USER_ID)
            )
            assert old_agent is not None
        finally:
            event.remove(engine, "before_cursor_execute", _on_cursor_old)

    async with TestSession() as new_db:
        engine = new_db.get_bind()
        event.listen(engine, "before_cursor_execute", _on_cursor_new)
        try:
            new_conv = await chat_service.get_owned_conversation_with_agent(
                new_db, conv_id, unit_context(TEST_USER_ID)
            )
            assert new_conv is not None
            assert new_conv.agent is not None
            assert new_conv.agent.model is not None
        finally:
            event.remove(engine, "before_cursor_execute", _on_cursor_new)

    assert not standalone_model_reads, "The agent row already includes its model."
    # Conversation/Agent base reads still save one query. Membership/account
    # refresh queries have their own security controls and aren't this invariant.
    assert select_count_new == select_count_old - 1, (
        f"old={select_count_old}, new={select_count_new} — "
        "단일 join 으로 정확히 1 query 절감 invariant 위반"
    )


# ---------------------------------------------------------------------------
# Scenario 3: MCP probe pulls credential fields through the unified
# interpolation path (no shadow `env_var_resolver` module).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_connect_and_list_interpolates_credentials(monkeypatch) -> None:
    from tests.authz.f12_mock_mcp import MockMcpServer

    server = MockMcpServer()
    server.install(monkeypatch)

    result = await mcp_client.connect_and_list(
        transport="streamable_http",
        url="https://mcp.example.com/api",
        headers={"Authorization": "=Bearer {{ $credentials.token }}"},
        credentials={"token": "secret-token"},
    )

    assert result["success"] is True
    assert result["server_info"]["name"] == "mock"
    assert [t["name"] for t in result["tools"]] == ["post_message"]
    assert {h.get("authorization") for _, h in server.requests} == {"Bearer secret-token"}


@pytest.mark.asyncio
async def test_mcp_connect_and_list_auto_injects_mcp_secret_header(monkeypatch) -> None:
    from tests.authz.f12_mock_mcp import MockMcpServer

    server = MockMcpServer()
    server.install(monkeypatch)

    result = await mcp_client.connect_and_list(
        transport="streamable_http",
        url="https://mcp.example.com/api",
        headers={},
        credentials={"secret": "per-user-secret"},
    )

    assert result["success"] is True
    assert {h.get("x-moldy-credential") for _, h in server.requests} == {"per-user-secret"}
    assert all("authorization" not in h for _, h in server.requests)


@pytest.mark.asyncio
async def test_mcp_connect_and_list_handles_unknown_transport() -> None:
    """Truly unknown transports surface the documented unsupported error.

    ``stdio`` is now wired up (M-MCP1c S17a) so probe it with a real
    ``connect_and_list`` call by passing an unsupported transport string
    instead.
    """

    result = await mcp_client.connect_and_list(transport="websocket", url=None)
    assert result["success"] is False
    assert "not supported" in result["error"]


@pytest.mark.asyncio
async def test_mcp_connect_and_list_stdio_requires_command() -> None:
    """The new stdio branch surfaces a friendly error when ``command`` is
    missing rather than spawning a half-configured subprocess."""

    result = await mcp_client.connect_and_list(transport="stdio", url=None)
    assert result["success"] is False
    assert "command" in (result["error"] or "").lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "fingerprint", "expected"),
    [
        ("pending", None, None),
        ("rejected", None, None),
        ("approved", None, {"approved_definition": None}),
        (
            "approved",
            "f" * 64,
            {
                "approved_definition": {
                    "description": "budget",
                    "input_schema": {"type": "object"},
                    "annotations": {"readOnlyHint": True},
                }
            },
        ),
    ],
)
async def test_build_tools_config_only_runs_reviewed_mcp_tools(
    db: AsyncSession, state: str, fingerprint: str | None, expected: dict | None
) -> None:
    """D11: pending and rejected tools never reach a run, even when an agent links them."""
    model = await _seed_user_and_model(db)
    agent = Agent(
        user_id=TEST_USER_ID,
        name="MCP Agent",
        system_prompt="hi",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    server = McpServer(
        user_id=TEST_USER_ID,
        name="Budget",
        transport="streamable_http",
        url="https://mcp.example.com/mcp",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add_all([agent, server])
    await db.flush()
    mcp_tool = McpTool(
        server_id=server.id,
        name="get_budget",
        description="budget",
        input_schema={"type": "object"},
        annotations_json={"readOnlyHint": True},
        review_state=state,
        approved_fingerprint=fingerprint,
    )
    db.add(mcp_tool)
    await db.flush()
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id))
    await db.commit()

    fetched = await chat_service.get_agent_with_tools(db, agent.id, unit_context(TEST_USER_ID))
    assert fetched is not None
    configs = await chat_service.build_tools_config(
        fetched, db=db, context=unit_context(TEST_USER_ID)
    )

    if expected is None:
        assert configs == []
    else:
        [entry] = configs
        assert entry["mcp_approved_definition"] == expected["approved_definition"]
