"""A real chat run (worker, graph, PostgreSQL checkpoint) over local MCP and HTTP servers."""

from __future__ import annotations

import asyncio
import contextlib
import sys
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastmcp import FastMCP
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from pydantic import PrivateAttr
from sqlalchemy import delete, select, update

from app.agent_runtime import checkpointer, mcp_tool_cache, prepared_run_inputs
from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.executor import execute_agent_stream_langgraph
from app.agent_runtime.identity import make_agent_runtime_name
from app.agent_runtime.prepared_run_inputs import MaterializerSeams
from app.config import settings
from app.credentials.creation import CredentialCreation
from app.mcp import review
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.memory import UserMemorySettings
from app.models.model import Model
from app.models.organization import Tenant
from app.models.resource_policy import ResourcePolicy
from app.models.tool import AgentToolLink, Tool
from app.models.user import User
from app.schemas.conversation_resume import InputRespondParams
from app.services import agent_execution_acceptance as acceptance
from app.services import conversation_run_worker as worker
from app.services import prepared_conversation_start
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_resume_execution import resume_conversation
from app.services.conversation_run_queue_worker_metadata import queue_current_user
from tests.authz import prepared_materialization_testkit as kit
from tests.authz.f07_support import FakeToolModel
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    create_test_credential,
    unit_context,
)
from tests.integration.test_conversation_queue_concurrency import (
    _postgres_session_factory,
    _seed_conversation,
)
from tests.mcp_http_fixture import serve

SCHEMA = {
    "type": "object",
    "properties": {"to": {"type": "string"}},
    "required": ["to"],
}


class _Reads(FakeToolModel):
    """Scripted answers; remembers the tool results every call was given."""

    _read: list[ToolMessage] = PrivateAttr(default_factory=list)

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self._read.extend(m for m in messages if isinstance(m, ToolMessage))
        return super()._generate(messages, *args, **kwargs)


class _LeasedReads(kit.GuardedScriptedModel):
    _read: list[ToolMessage] = PrivateAttr(default_factory=list)

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self._read.extend(m for m in messages if isinstance(m, ToolMessage))
        return super()._generate(messages, *args, **kwargs)


def tool_calls(*items: tuple[str, dict[str, Any]], prefix: str = "call") -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"id": f"{prefix}-{i}", "name": name, "args": args, "type": "tool_call"}
            for i, (name, args) in enumerate(items, 1)
        ],
    )


@contextlib.contextmanager
def mail_server(seen: list[str], *names: str) -> Iterator[str]:
    """An MCP server whose tools ``names`` add themselves to ``seen``."""
    server = FastMCP("mail")

    def add(name: str) -> None:
        def run(to: str) -> str:
            seen.append(name)
            return f"{name}: {to}"

        server.tool(run, name=name)

    for name in names:
        add(name)
    with serve(server) as (url, _):
        yield url


@contextlib.asynccontextmanager
async def web_server(answer: Callable[[str], tuple[int, bytes] | None]) -> AsyncIterator[str]:
    """An HTTP server: ``answer(path)`` gives the status and body, or ``None`` to hang up."""

    async def serve_one(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        path = (await reader.readline()).decode().split()[1].strip("/")
        if (answered := answer(path)) is not None:
            status, body = answered
            writer.write(
                f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve_one, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()


@dataclass
class Chat:
    sessions: Any
    user_id: uuid.UUID
    agent_id: uuid.UUID
    conversation_id: uuid.UUID
    patch: pytest.MonkeyPatch
    owner_id: uuid.UUID | None = None
    """The agent that holds the tools: the chat's own, or the linked child."""
    tools: dict[str, uuid.UUID] = field(default_factory=dict)
    leases: int = 0
    read: list[ToolMessage] = field(default_factory=list)
    _child_model: str = ""
    _leased: dict[str, list[BaseMessage]] = field(default_factory=dict)

    @property
    def context(self) -> Any:
        return unit_context(self.user_id)

    @property
    def child(self) -> str:
        return make_agent_runtime_name(self.owner_id or self.agent_id)

    async def add_child(self) -> None:
        async with self.sessions() as db:
            parent = await db.get(Agent, self.agent_id)
            model = Model(provider="openai", model_name=f"c-{uuid.uuid4().hex}", display_name="C")
            db.add(model)
            await db.flush()
            child = Agent(
                user_id=self.user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                name="Mailer",
                description="sends mail",
                system_prompt="Mail.",
                model_id=model.id,
                llm_credential_id=parent.llm_credential_id,
            )
            db.add(child)
            await db.flush()
            db.add(AgentSubAgentLink(parent_agent_id=self.agent_id, sub_agent_id=child.id))
            await db.commit()
            self.owner_id, self._child_model = child.id, model.model_name

    async def add_mcp(self, url: str, *names: str) -> None:
        async with self.sessions() as db:
            server = McpServer(
                user_id=self.user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                name="mail",
                transport="streamable_http",
                url=url,
                credential_mode="none",
                status="connected",
            )
            db.add(server)
            await db.flush()
            for name in names:
                row = McpTool(server_id=server.id, name=name, description=name, input_schema=SCHEMA)
                row.approved_fingerprint = review.fingerprint(
                    name, review.Definition.from_row(row), url
                )
                db.add(row)
                await db.flush()
                self.tools[name] = row.id
                db.add(
                    AgentMcpToolLink(
                        agent_id=self.owner_id or self.agent_id, mcp_tool_id=row.id, required=True
                    )
                )
            await db.commit()

    async def add_http(self, url: str, *names: str, method: str = "POST") -> None:
        async with self.sessions() as db:
            for name in names:
                row = Tool(
                    user_id=self.user_id,
                    org_id=TEST_ORG_ID,
                    tenant_id=TEST_TENANT_ID,
                    definition_key="http_request",
                    name=name,
                    enabled=True,
                    parameters={"method": method, "url": f"{url}/{name}"},
                )
                db.add(row)
                await db.flush()
                self.tools[name] = row.id
                db.add(AgentToolLink(agent_id=self.owner_id or self.agent_id, tool_id=row.id))
            await db.commit()

    async def set_tool(self, name: str, **values: Any) -> None:
        """Change the tool's own settings."""
        async with self.sessions() as db:
            for table in (McpTool, Tool):
                await db.execute(update(table).where(table.id == self.tools[name]).values(**values))
            await db.commit()

    async def unlink(self, name: str) -> None:
        async with self.sessions() as db:
            tool_id = self.tools[name]
            await db.execute(
                delete(AgentMcpToolLink).where(AgentMcpToolLink.mcp_tool_id == tool_id)
            )
            await db.execute(delete(AgentToolLink).where(AgentToolLink.tool_id == tool_id))
            await db.commit()

    async def company_level(self, action: str | None) -> None:
        """The company's rule for tools that change something outside (``None``: its default)."""
        async with self.sessions() as db:
            tenant = await db.get(Tenant, TEST_TENANT_ID)
            kept = {k: v for k, v in (tenant.settings or {}).items() if k != "guardrails"}
            rule = {"mode": "open", "tool_risk": {"external_mutation": action}}
            tenant.settings = {**kept, "guardrails": rule} if action else kept
            await db.commit()

    async def company_tool_off(self, key: str) -> None:
        async with self.sessions() as db:
            db.add(
                ResourcePolicy(
                    tenant_id=TEST_TENANT_ID,
                    org_id=None,
                    resource_key=key,
                    enabled=False,
                    updated_by=self.user_id,
                )
            )
            await db.commit()

    async def use_leases(self) -> None:
        """Take the prepared path: no memory writing and no execution contract."""
        self.patch.setattr(settings, "execution_contract_mode", "off")
        async with self.sessions() as db:
            db.add(UserMemorySettings(user_id=self.user_id, memory_write_policy="off"))
            await db.commit()

        def factory(spec: Any, guard: Any) -> Any:
            self.leases += 1
            who = "child" if spec.model_name == self._child_model else "root"
            model = _LeasedReads(responses=list(self._leased[who]))
            model._guard, model._tag, model._read = guard, spec.model_name, self.read
            return kit.FakeOwned(model)

        self.patch.setattr(
            prepared_run_inputs,
            "materializer_seams",
            lambda: MaterializerSeams(model_factory=factory),
        )

    def script(self, root: Sequence[AIMessage], child: Sequence[AIMessage] = ()) -> None:
        """What the models answer: the root's first message, the child's, the root's others."""
        first = root[:1] if len(root) > 1 else []
        model = _Reads(responses=[*first, *child, *root[len(first) :]])
        self.read = model._read
        self.patch.setattr(builder, "_build_model_candidates", lambda _cfg: [model])
        self._leased = {"root": list(root), "child": list(child)}

    async def start(self) -> ConversationRun:
        asked = acceptance.OwnedExecutionRequest(
            root_agent_id=self.agent_id,
            conversation_id=self.conversation_id,
            context=self.context,
            source="chat",
            input_preview="go",
        )
        async with self.sessions() as db:
            proof = await acceptance.acquire_execution_proof(
                db,
                self.context,
                root_agent_id=self.agent_id,
                conversation_ids=(self.conversation_id,),
            )
            accepted = await acceptance._accept_execution(db, asked, proof)
            await db.commit()
            user = queue_current_user(await db.get(User, self.user_id))
            cfg = await resolve_agent_context(db, self.conversation_id, user, context=self.context)
            await db.commit()
        await worker.start_conversation_run(
            run_id=accepted.run_id,
            conversation_id=self.conversation_id,
            cfg=cfg,
            user=user,
            input_payload={"messages": [{"role": "user", "content": "go"}]},
            moldy_source="chat",
            executor_fn=execute_agent_stream_langgraph,
        )
        return await self._finished(accepted.run_id)

    async def asked(self) -> list[str]:
        """The calls on the latest approval card."""
        return [str(action.get("name")) for action in (await self._card()).actions]

    async def _card(self) -> ApprovalRequest:
        async with self.sessions() as db:
            card = await db.scalar(
                select(ApprovalRequest)
                .where(ApprovalRequest.conversation_id == self.conversation_id)
                .order_by(ApprovalRequest.created_at.desc())
                .limit(1)
            )
        assert card is not None
        return card

    async def answer(self, *decisions: dict[str, Any]) -> ConversationRun:
        """Answer the card through the product's resume entry point."""
        await mcp_tool_cache.clear_mcp_tool_cache()
        card = await self._card()
        async with self.sessions() as db:
            run_id = await resume_conversation(
                conversation=await db.get(Conversation, self.conversation_id),
                params=InputRespondParams(
                    interrupt_id=card.interrupt_id, response={"decisions": list(decisions)}
                ),
                request_id="r1",
                request=None,
                db=db,
                user=queue_current_user(await db.get(User, self.user_id)),
                context=self.context,
            )
        return await self._finished(run_id)

    async def _finished(self, run_id: uuid.UUID) -> ConversationRun:
        task = worker.get_run_task_registry().get(run_id)
        if task is not None:
            with contextlib.suppress(Exception):
                await task
        async with self.sessions() as db:
            run = await db.get(ConversationRun, run_id)
        assert run is not None
        return run


@contextlib.asynccontextmanager
async def open_chat(patch: pytest.MonkeyPatch) -> AsyncIterator[Chat]:
    from app.database import tenant_session
    from app.mcp import decisions

    sessions, engine = _postgres_session_factory()
    for name, module in list(sys.modules.items()):
        if name.startswith("app.") and "async_session" in vars(module):
            patch.setattr(module, "async_session", sessions)
    patch.setattr(decisions, "tenant_session", lambda ctx: tenant_session(ctx, maker=sessions))
    patch.setattr(settings, "outbound_private_allowed_hosts", "127.0.0.1")
    await mcp_tool_cache.clear_mcp_tool_cache()
    prepared_conversation_start.FALLBACKS.clear()
    try:
        await checkpointer.init_checkpointer(settings.database_url_sync)
        chat = Chat(sessions, *await _seed_conversation(sessions), patch)
        async with sessions() as db:
            key = await create_test_credential(
                db, CredentialCreation("openai", "llm", {"api_key": "x"}), chat.context
            )
            await db.execute(
                update(Agent).where(Agent.id == chat.agent_id).values(llm_credential_id=key.id)
            )
            await db.commit()
        try:
            yield chat
        finally:
            await chat.company_level(None)
            async with sessions() as db:
                await db.execute(delete(ResourcePolicy))
                await db.commit()
    finally:
        await checkpointer.shutdown_checkpointer()
        await engine.dispose()


def trust_read_only(patch: pytest.MonkeyPatch, url: str) -> None:
    """Take the server's word that a tool only reads."""
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    patch.setattr(settings, "mcp_read_only_trusted_origins", frozenset({origin}))
