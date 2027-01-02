"""With row-level security on, the keys other members lent are still found to be hidden."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz import runtime
from app.authz.org_context import OrgContext
from app.config import settings
from app.credentials import tenant_encryption
from app.database import ShieldedAsyncSession, tenant_session
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation import Conversation
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.model import Model
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool import AgentToolLink, Tool
from app.services.chat.secrets import collect_conversation_secret_values, require_masked_read
from tests.authz.f05_support import enforce
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.tenant_members_native_fixture import NativeSessions, seed_admin_race

pytestmark = pytest.mark.integration

TOOL_KEY, SERVER_KEY, BOUND_KEY = (f"made-up-{name}-key-3f90" for name in ("tool", "mcp", "bound"))


async def _key(db: AsyncSession, scope: dict[str, UUID], value: str) -> Credential:
    row = Credential(
        **scope, definition_key="http_bearer", name=value, data_encrypted="x", key_id="x"
    )
    db.add(row)
    await db.flush()
    await tenant_encryption.seal(row, {"token": value}, db=db)
    return row


async def _agent(db: AsyncSession, scope: dict[str, UUID], mode: str) -> Agent:
    model = Model(provider="openai", model_name=f"m-{uuid4().hex[:6]}", display_name="M")
    db.add(model)
    await db.flush()
    agent = Agent(**scope, name="A", system_prompt="p", model_id=model.id, identity_mode=mode)
    db.add(agent)
    await db.flush()
    return agent


async def _tool(db: AsyncSession, scope: dict[str, UUID], agent: Agent, **fields: object) -> Tool:
    row = Tool(**scope, definition_key="http_request", name="t", parameters={}, **fields)
    db.add(row)
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=row.id))
    return row


async def test_keys_lent_by_another_member_are_collected_with_postgres_rls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool and a server with their owner's key, and a tool of the owner's subagent that
    runs with the account its owner connected."""
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(runtime, "_current", enforce())
    with rls_lab() as lab:
        admin = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url), pool_size=1, max_overflow=0)
        seed = async_sessionmaker(admin, expire_on_commit=False)
        session = async_sessionmaker(app, class_=ShieldedAsyncSession)
        try:
            company = await seed_admin_race(NativeSessions(seed, seed, seed))
            caller, owner = company.actors[0].id, company.actors[1].id
            place = {"tenant_id": company.tenant_id, "org_id": company.organization_ids[0]}
            mine, theirs = {**place, "user_id": caller}, {**place, "user_id": owner}
            async with seed.begin() as db:
                parent = await _agent(db, mine, "per_user")
                child = await _agent(db, theirs, "fixed")
                db.add(AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=child.id))
                lent = await _key(db, theirs, TOOL_KEY)
                await _tool(db, theirs, parent, credential_id=lent.id)
                server = McpServer(
                    **theirs,
                    name="srv",
                    transport="streamable_http",
                    url="https://mcp.example.test",
                    credential_id=(await _key(db, theirs, SERVER_KEY)).id,
                )
                db.add(server)
                await db.flush()
                mcp_tool = McpTool(server_id=server.id, name="srv-tool", input_schema={})
                db.add(mcp_tool)
                await db.flush()
                db.add(AgentMcpToolLink(agent_id=parent.id, mcp_tool_id=mcp_tool.id))
                own_account = {
                    "credential_mode": "per_user",
                    "credential_definition_key": "http_bearer",
                }
                bound = await _tool(db, theirs, child, **own_account)
                db.add(
                    ResourceCredentialBinding(
                        **theirs,
                        resource_type="tool",
                        resource_id=bound.id,
                        credential_id=(await _key(db, theirs, BOUND_KEY)).id,
                    )
                )
                conversation = Conversation(
                    **mine,
                    agent_id=parent.id,
                    agent_name_snapshot="A",
                    last_activity_at=datetime.now(UTC),
                )
                db.add(conversation)
            context = OrgContext(place["org_id"], company.tenant_id, caller)
            async with tenant_session(context, maker=session) as db:
                row = await db.get_one(Conversation, conversation.id)
                found = await collect_conversation_secret_values(db, row, context)
                await require_masked_read(db, parent.id, context)
            assert {TOOL_KEY, SERVER_KEY, BOUND_KEY} <= found

            async with seed.begin() as db:
                (await db.get_one(Credential, lent.id)).data_encrypted = "cannot-be-opened"
            async with tenant_session(context, maker=session) as db:
                row = await db.get_one(Conversation, conversation.id)
                with pytest.raises(AppError) as refused:
                    await collect_conversation_secret_values(db, row, context)
            assert refused.value.code == "CONVERSATION_KEYS_UNAVAILABLE"
        finally:
            await app.dispose()
            await admin.dispose()
