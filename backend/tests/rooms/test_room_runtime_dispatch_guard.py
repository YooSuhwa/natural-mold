"""Exercise Rooms admission at the installed graph's model, tool and delegation boundaries."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from deepagents.backends import StateBackend
from langchain.agents import create_agent
from langchain.agents.middleware import ModelFallbackMiddleware
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.e2e_scripted_model import (
    TOKEN_USAGE_MARKER,
    TOKEN_USAGE_METADATA,
    E2EScriptedChatModel,
)
from app.agent_runtime.lease_dispatch_permit import (
    DispatchDeniedError,
    DispatchPermit,
    PermitKind,
    open_dispatch_permit,
)
from app.agent_runtime.prepared_run_registry import PreparedRunRegistry
from app.agent_runtime.private_chat_summarization import private_chat_summarizer
from app.agent_runtime.room_call_guard import RoomCallGuard
from app.agent_runtime.room_credentials import room_actor_policy
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.runtime_config import (
    AgentConfig,
    PreparedRunBinding,
    PreparedRunLease,
)
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.config import settings
from app.feature_settings import ROOM_ALLOW_UNMEASURED_COST, with_feature
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_work_budget import RoomBudgetExceeded
from app.tenancy.attribution import attribute_run
from tests.authz import prepared_run_testkit as lease_kit
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


class _ScriptedProvider(FakeMessagesListChatModel):
    reply: Callable[[], AIMessage]

    def bind_tools(self, tools: Any, **kwargs: Any) -> _ScriptedProvider:
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self.reply())])

    async def _agenerate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        return self._generate(messages, *args, **kwargs)


def _call(name: str, **args: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": str(uuid4())}])


def _guard() -> RoomCallGuard:
    # Each case below changes authority while the real graph is running. The DB
    # recheck itself is exercised by the execution-scope and credential tests.
    return RoomCallGuard(Mock(spec=RoomExecutionContext), Mock())


async def test_scripted_model_binding_preserves_live_room_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard = _guard()
    route = uuid4()
    verify = AsyncMock(side_effect=[None, PermissionError("room_access_revoked")])
    monkeypatch.setattr(guard, "verify", verify)
    base = E2EScriptedChatModel()
    bound = guard.model(base, route).bind_tools([{"name": "read_note"}])
    message = await bound.ainvoke(TOKEN_USAGE_MARKER)
    assert isinstance(message, AIMessage) and message.usage_metadata == TOKEN_USAGE_METADATA
    with pytest.raises(PermissionError, match="room_access_revoked"):
        await bound.ainvoke(TOKEN_USAGE_MARKER)
    assert [call.kwargs for call in verify.await_args_list] == [
        {"before_model": True, "model_id": route},
        {"before_model": True, "model_id": route},
    ]
    assert base.callbacks is None


async def test_a_room_model_cannot_send_synchronously_or_change_the_shared_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard = _guard()
    checks: list[UUID | None] = []

    async def admit(
        *, before_model: bool = False, before_tool: bool = False, model_id: UUID | None = None
    ) -> None:
        if before_model:
            checks.append(model_id)

    monkeypatch.setattr(guard, "verify", admit)
    route = uuid4()
    sends: list[str] = []

    def respond() -> AIMessage:
        sends.append("sent")
        return AIMessage("done")

    base = _ScriptedProvider(responses=[], reply=respond)
    model = guard.model(base, route)
    call_id = uuid4()
    assert (await model.ainvoke("using the room", config={"run_id": call_id})).content == "done"
    assert (await base.ainvoke("ordinary conversation")).content == "done"
    assert checks == [route]
    for _ in range(2):
        with pytest.raises(PermissionError, match="room_model_requires_async_admission"):
            model.invoke("synchronous call", config={"run_id": call_id})
    assert sends == ["sent", "sent"]


@pytest.mark.parametrize("revoke_at", ["model", "tool"])
async def test_revocation_stops_the_next_tool_or_model(
    monkeypatch: pytest.MonkeyPatch, revoke_at: str
) -> None:
    guard = _guard()
    route = uuid4()
    active = True
    effects: list[str] = []

    async def authorize(
        *, before_model: bool = False, before_tool: bool = False, model_id: UUID | None = None
    ) -> None:
        if before_model:
            assert model_id == route
        if not active:
            raise PermissionError("room_access_revoked")

    monkeypatch.setattr(guard, "verify", authorize)

    @tool
    def read_note() -> str:
        """Read the approved room note."""
        nonlocal active
        effects.append("tool")
        active = False
        return "Fixture note"

    def response() -> AIMessage:
        nonlocal active
        effects.append("model")
        active = revoke_at != "model"
        return _call("read_note")

    model = guard.model(_ScriptedProvider(responses=[], reply=response), route)
    graph = build_agent(model, [read_note], "Read the note once.", middleware=[guard])
    with pytest.raises(PermissionError, match="room_access_revoked"):
        await graph.ainvoke({"messages": [HumanMessage("Read the room note")]})
    assert effects == (["model"] if revoke_at == "model" else ["model", "tool"])


@pytest.mark.parametrize("child_name", ["general-purpose", "reviewer"])
async def test_implicit_and_linked_children_recheck_before_their_tool(
    monkeypatch: pytest.MonkeyPatch, child_name: str
) -> None:
    root = _guard()
    child = root if child_name == "general-purpose" else _guard()
    root_id, child_id = uuid4(), uuid4()
    checks: list[tuple[RoomCallGuard, str]] = []
    providers: list[str] = []
    tool_effects: list[str] = []
    allowed = True

    async def verify(
        self: RoomCallGuard,
        *,
        before_model: bool = False,
        before_tool: bool = False,
        model_id: UUID | None = None,
    ) -> None:
        if before_model:
            assert model_id == (root_id if self is root else child_id)
        if not allowed:
            raise PermissionError("room_access_revoked")

    original = RoomCallGuard.awrap_tool_call

    async def observe(self: RoomCallGuard, request: Any, handler: Any) -> Any:
        checks.append((self, request.tool_call["name"]))
        return await original(self, request, handler)

    monkeypatch.setattr(RoomCallGuard, "verify", verify)
    monkeypatch.setattr(RoomCallGuard, "awrap_tool_call", observe)

    @tool
    def read_note() -> str:
        """Read the review note."""
        tool_effects.append("read_note")
        return "Fixture note"

    def delegate() -> AIMessage:
        providers.append("root")
        return _call("task", subagent_type=child_name, description="Review the note")

    def review() -> AIMessage:
        nonlocal allowed
        providers.append("child")
        allowed = False
        return _call("read_note")

    def root_response() -> AIMessage:
        return delegate() if not providers else review()

    model = root.model(_ScriptedProvider(responses=[], reply=root_response), root_id)
    children = None
    if child is not root:
        children = [
            {
                "name": child_name,
                "description": "Review notes",
                "system_prompt": "Review the note.",
                "model": child.model(_ScriptedProvider(responses=[], reply=review), child_id),
                "tools": [read_note],
                "middleware": [child],
            }
        ]
    graph = build_agent(
        model, [read_note], "Delegate the review.", middleware=[root], subagents=children
    )
    with pytest.raises(PermissionError, match="room_access_revoked"):
        await graph.ainvoke({"messages": [HumanMessage("Review the note")]})
    assert providers == ["root", "child"]
    assert (root, "task") in checks and (child, "read_note") in checks
    assert not tool_effects


async def test_fallback_and_summary_charge_the_actual_provider_before_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard = _guard()
    primary_id, fallback_id = uuid4(), uuid4()
    authorized: list[UUID | None] = []
    sends: list[str] = []

    async def priced(
        *, before_model: bool = False, before_tool: bool = False, model_id: UUID | None = None
    ) -> None:
        if before_model:
            authorized.append(model_id)
            if model_id == fallback_id:
                raise PermissionError("room_budget_exceeded")

    def fails() -> AIMessage:
        sends.append("primary")
        raise RuntimeError("provider unavailable")

    def expensive() -> AIMessage:
        sends.append("expensive")
        return AIMessage("Accepted")

    monkeypatch.setattr(guard, "verify", priced)
    primary = guard.model(_ScriptedProvider(responses=[], reply=fails), primary_id)
    fallback = guard.model(_ScriptedProvider(responses=[], reply=expensive), fallback_id)
    # No configured tools: every attempted fallback still passes the model boundary.
    graph = create_agent(primary, tools=[], middleware=[ModelFallbackMiddleware(fallback), guard])
    with pytest.raises(PermissionError, match="room_budget_exceeded"):
        await graph.ainvoke({"messages": [HumanMessage("Make a summary")]})
    assert authorized == [primary_id, fallback_id]
    assert sends == ["primary"]
    authorized.clear()
    summary = private_chat_summarizer(fallback, StateBackend())
    with pytest.raises(PermissionError, match="room_budget_exceeded"):
        await summary._acreate_summary([HumanMessage("Summarize this note")])  # noqa: SLF001
    # The installed summarizer can retry a refused attempt. Each attempt gets
    # the same denied model price and none of them reaches the provider.
    assert authorized and set(authorized) == {fallback_id}
    assert sends == ["primary"]


_ROOM_PROVIDER = "provider:root:primary:e2e_scripted:room-test"
_ROOM_CHILD_TOOL = "tool:root/general-purpose:builtin:current_datetime"


@pytest.fixture
async def prepared_room(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[ExecutionRows, Model, PreparedRunLease]]:
    authz = await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    rows = await seed_unit_room_execution(db)
    db.add(
        ConversationRunAgent(
            run_id=rows.run.id,
            agent_id=rows.agent.id,
            agent_id_snapshot=rows.agent.id,
            role="root",
            path=[],
            identity_mode_at_accept=rows.agent.identity_mode,
            **attribute_run("chat", rows.actor, rows.agent).participant_columns(),
        )
    )
    model = await db.get(Model, rows.agent.model_id)
    tenant = await db.get(Tenant, rows.actor.tenant_id)
    assert model is not None and tenant is not None
    tenant.settings = with_feature(tenant.settings, ROOM_ALLOW_UNMEASURED_COST, False)
    model.provider = "e2e_scripted"
    model.model_name = "room-test"
    model.cost_per_input_token = Decimal(0)
    model.cost_per_output_token = Decimal(0)
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    await db.commit()
    room = await room_context_for_run(db, rows.run.id, actor=rows.actor, authz=authz)
    assert room is not None
    cfg = AgentConfig(
        provider=model.provider,
        model_name=model.model_name,
        model_id=str(model.id),
        api_key=None,
        base_url=None,
        system_prompt="test",
        tools_config=[],
        org_context=room,
        thread_id=str(room.conversation_id),
        user_id=str(room.user_id),
        caller_user_id=str(room.user_id),
        agent_id=str(room.agent_id),
        agent_owner_user_id=str(room.agent_owner_user_id),
        identity_mode=room.identity_mode,
        credential_subject_user_id=str(room.credential_subject_user_id),
        agent_runtime_name=rows.agent.runtime_name,
    )
    binding = PreparedRunBinding(
        room.tenant_id,
        room.org_id,
        room.user_id,
        room.agent_id,
        room.conversation_id,
        rows.run.id,
        cfg.thread_id,
        ("root", "root/general-purpose"),
        room_context=room,
    )
    registry = PreparedRunRegistry()
    monkeypatch.setattr("app.agent_runtime.prepared_run_registry._registry", registry)
    token = registry.reserve(binding)
    lease = replace(
        lease_kit.lease(binding, token),
        room_actor_policies={"root": room_actor_policy(cfg)},
        descriptor_ids=frozenset({_ROOM_PROVIDER, _ROOM_CHILD_TOOL}),
    )
    await registry.stage(lease)
    registry.activate(binding.run_id, token=token, digest=lease.digest)
    await db.commit()
    try:
        yield rows, model, lease
    finally:
        await registry.terminalize(binding.run_id)


def _room_permit(
    lease: PreparedRunLease, kind: PermitKind
) -> AbstractAsyncContextManager[DispatchPermit]:
    descriptor = _ROOM_CHILD_TOOL if kind == "tool" else _ROOM_PROVIDER
    return open_dispatch_permit(
        lease,
        kind=kind,
        descriptor_id=descriptor,
        allowed_descriptors=lease.descriptor_ids,
        session_factory=TestSession,
    )


@pytest.mark.parametrize("kind", ["provider", "summary"])
async def test_prepared_room_rechecks_the_actual_model_quote_each_send(
    db: AsyncSession,
    prepared_room: tuple[ExecutionRows, Model, PreparedRunLease],
    kind: PermitKind,
) -> None:
    _, model, lease = prepared_room
    reached = []
    async with _room_permit(lease, kind):
        reached.append("first send")
    model.cost_per_input_token = Decimal("0.001")
    await db.commit()
    async with _room_permit(lease, "tool"):
        reached.append("authorized child tool")
    with pytest.raises((DispatchDeniedError, RoomBudgetExceeded)) as denied:
        async with _room_permit(lease, kind):
            reached.append("unquoted send")
    assert denied.value.code == "ROOM_BUDGET_EXCEEDED"
    assert reached == ["first send", "authorized child tool"]


@pytest.mark.parametrize("kind", ["tool", "provider"])
@pytest.mark.parametrize("revoke", ["room_member", "organization_archive"])
async def test_prepared_room_rechecks_revocation_after_successful_dispatch(
    db: AsyncSession,
    prepared_room: tuple[ExecutionRows, Model, PreparedRunLease],
    kind: PermitKind,
    revoke: str,
) -> None:
    rows, _, lease = prepared_room
    async with _room_permit(lease, kind) as permit:
        assert not permit.archived_bypass
    if revoke == "room_member":
        rows.period.ended_at = datetime.now(UTC)
    else:
        organization = await db.get(Organization, rows.actor.org_id)
        assert organization is not None
        organization.status = "archived"
        organization.archived_at = datetime.now(UTC)
    await db.commit()
    with pytest.raises(DispatchDeniedError) as denied:
        async with _room_permit(lease, kind):
            pytest.fail("revoked room execution reached a leaf")
    assert denied.value.code == "ROOM_NOT_FOUND"


async def test_unmetered_send_is_committed_before_dispatch_and_blocks_next_strict_call(
    prepared_room: tuple[ExecutionRows, Model, PreparedRunLease], monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, model, lease = prepared_room
    ctx = lease.binding.room_context
    assert ctx is not None
    guard = RoomCallGuard(ctx, lease.room_actor_policies["root"])
    monkeypatch.setattr("app.database.async_session", TestSession)
    await guard.verify(before_model=True, model_id=model.id, unmetered=True)
    with pytest.raises(RoomBudgetExceeded):
        await guard.verify(before_model=True, model_id=model.id, unmetered=True)
    async with TestSession() as observed:
        assert (
            await observed.scalar(
                select(RoomAssignmentRun.unmeasured_aux_calls).where(
                    RoomAssignmentRun.run_id == rows.run.id
                )
            )
            == 1
        )
