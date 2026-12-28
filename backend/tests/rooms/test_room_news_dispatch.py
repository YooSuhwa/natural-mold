"""The registered news leaf can consume one audited Room approval for one external GET."""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool
from sqlalchemy import select

from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.conversation_gate.room_text import read_room_text_policy
from app.database import Base
from app.exceptions import AppError
from app.models.approval_grant import ApprovalGrant
from app.models.approval_request import ApprovalRequest
from app.models.audit_event import AuditEvent
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.room import RoomMemberPeriod
from app.models.room_work_execution import RoomAssignmentRun
from app.services import credential_binding_service
from app.services.conversation_run_state import transition_run
from app.services.room_work import dispatch_room_assignment
from tests.authz.d04_support import OTHER_USER_ID
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_held_connection import NEWS_CALL_ID, NEWS_QUERY, NewsRun, _start_news_run
from tests.rooms.test_room_native_connection_support import (
    CLIENT_ID,
    CLIENT_SECRET,
    NEWS,
    compile_news_graph,
)
from tests.rooms.test_room_retry_versions import scene
from tests.test_conversation_gate_model import _RecordingModel

__all__ = ["scene"]


async def _reviewed_tool(
    paused: NewsRun, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, decision: str
) -> tuple[BaseTool, RunFence, UUID, UUID]:
    async with TestSession() as db:
        approval = (
            await db.scalars(select(ApprovalRequest).where(ApprovalRequest.run_id == paused.run_id))
        ).one()
        assert approval.status == "pending" and approval.interrupt_id == paused.interrupt_id
        parent = await db.get_one(ConversationRun, paused.run_id)
        assert parent.metadata_json and re.fullmatch(
            r"[a-f0-9]{64}", parent.metadata_json["room_news_approval_digest"]
        )
        assert NEWS_QUERY not in repr(approval.actions)
        approval_id = approval.id
    response = await client.post(
        f"/api/approvals/{approval_id}/decision", json={"decisions": [{"type": decision}]}
    )
    assert response.status_code == 200, response.text
    async with TestSession() as db:
        await dispatch_room_assignment(db, paused.assignment_id, authz=paused.scene.authz)
        await db.commit()
        approval = await db.get_one(ApprovalRequest, approval_id)
        assert approval.resumed_run_id is not None
        child = await db.get_one(ConversationRun, approval.resumed_run_id)
        assert child.parent_run_id == paused.run_id
        await transition_run(db, child, "running")
        fence = claim_run_owner(child, "room-news-test-worker")
        await db.commit()
        link = (
            await db.scalars(select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == child.id))
        ).one()
        assert link.parent_run_id == paused.run_id and link.input_id is not None
        context = await room_context_for_run(
            db, child.id, input_id=link.input_id, actor=paused.scene.actor, authz=paused.scene.authz
        )
        policy = await read_room_text_policy(db, context.tenant_id)
        graph = await compile_news_graph(
            db,
            context,
            policy,
            _RecordingModel(responses=[AIMessage("Done")]),
            paused.store,
            monkeypatch,
        )
        audit = (
            await db.scalars(
                select(AuditEvent).where(
                    AuditEvent.target_id == str(approval_id),
                    AuditEvent.action == "approval.decided",
                )
            )
        ).one()
        assert audit.actor_user_id == paused.scene.actor.user_id
        return graph.nodes["tools"].bound.tools_by_name[NEWS], fence, approval_id, audit.id


@asynccontextmanager
async def _temporarily_change(
    model: type[Base], row_id: UUID, field: str, value: object
) -> AsyncIterator[None]:
    async with TestSession() as db:
        row = await db.get_one(model, row_id)
        previous = getattr(row, field)
        revision = row.updated_at if isinstance(row, Credential) else None
        setattr(row, field, value)
        await db.commit()
    try:
        yield
    finally:
        async with TestSession() as db:
            row = await db.get_one(model, row_id)
            setattr(row, field, previous)
            if isinstance(row, Credential) and revision is not None:
                row.updated_at = revision
            await db.commit()


@pytest.mark.parametrize(
    ("decision", "supplier_timeout"),
    [("approve", False), ("reject", False), ("approve", True)],
    ids=["approve", "reject", "supplier-timeout"],
)
async def test_only_exact_audited_call_can_send_one_news_request(
    scene: DirectWork,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
    supplier_timeout: bool,
) -> None:
    source = await _start_news_run(
        scene, client, test_app, monkeypatch, expire=False, profile=not supplier_timeout
    )
    tool, fence, approval_id, audit_id = await _reviewed_tool(source, client, monkeypatch, decision)
    monkeypatch.setattr("app.database.async_session", TestSession)
    seen: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == "GET"
        assert request.url.copy_with(query=None) == "https://openapi.naver.com/v1/search/news.json"
        assert request.url.params["query"] == NEWS_QUERY
        assert request.headers["X-Naver-Client-Id"] == CLIENT_ID
        assert request.headers["X-Naver-Client-Secret"] == CLIENT_SECRET
        if supplier_timeout:
            raise httpx.ReadTimeout("supplier-private-error", request=request)
        return httpx.Response(200, json={"total": 17, "items": [{"title": "supplier-only text"}]})

    monkeypatch.setattr(
        "app.agent_runtime.room_news_connection.outbound_http_client",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(provider)),
    )

    async def invoke(query: str = NEWS_QUERY, call_id: str = NEWS_CALL_ID) -> ToolMessage:
        with run_fence_scope(fence):
            return await tool.ainvoke(
                {"type": "tool_call", "name": NEWS, "args": {"query": query}, "id": call_id}
            )

    if decision == "reject":
        with pytest.raises(AppError):
            await invoke()
        assert not seen
        return
    if supplier_timeout:
        with pytest.raises(AppError) as failure:
            await invoke()
        assert "supplier-private-error" not in str(failure.value)
        assert len(seen) == 1
        with pytest.raises(AppError):
            await invoke()
        assert len(seen) == 1
        return
    for query, call_id in ((NEWS_QUERY, "different_call"), ("different terms", NEWS_CALL_ID)):
        with pytest.raises(AppError):
            await invoke(query, call_id)
    for model, row_id, field, value in (
        (ApprovalRequest, approval_id, "decided_by", OTHER_USER_ID),
        (AuditEvent, audit_id, "event_metadata", {}),
        (Credential, source.credential_id, "status", "expired"),
        (RoomMemberPeriod, source.scene.period.id, "ended_at", datetime.now(UTC)),
    ):
        async with _temporarily_change(model, row_id, field, value):
            with pytest.raises(AppError):
                await invoke()
    async with TestSession() as db:
        parent = await db.get_one(ConversationRun, source.run_id)
        assert parent.metadata_json is not None
        altered = {**parent.metadata_json, "room_news_approval_digest": "0" * 64}
        child = await db.get_one(ConversationRun, fence.run_id)
        incomplete = dict(child.metadata_json or {})
        del incomplete["room_connection_tool_id"]
        malformed = {**(child.metadata_json or {}), "room_news_dispatch_digest": None}
    for row_id, metadata in (
        (source.run_id, altered),
        (fence.run_id, incomplete),
        (fence.run_id, malformed),
    ):
        async with _temporarily_change(ConversationRun, row_id, "metadata_json", metadata):
            with pytest.raises(AppError):
                await invoke()
    async with TestSession() as db:
        await credential_binding_service.unbind(
            db, source.scene.actor, resource_type="tool", resource_id=source.tool_id
        )
        await db.commit()
    with pytest.raises(AppError):
        await invoke()
    async with TestSession() as db:
        bound = await credential_binding_service.bind(
            db,
            source.scene.actor,
            source.scene.authz,
            resource_type="tool",
            resource_id=source.tool_id,
            credential_id=source.credential_id,
        )
        assert bound.profile_id and bound.credential_id == source.credential_id
        profile_id = bound.profile_id
        await db.commit()
    assert not seen
    received = await invoke()
    assert (received.status, received.content, received.tool_call_id) == (
        "success",
        "17",
        NEWS_CALL_ID,
    )
    with pytest.raises(AppError):
        await invoke()
    assert len(seen) == 1
    async with TestSession() as db:
        child = await db.get_one(ConversationRun, fence.run_id)
        grant = await db.scalar(
            select(ApprovalGrant).where(ApprovalGrant.approval_request_id == approval_id)
        )
        assert grant and grant.status == "consumed" and grant.consumed_run_id == child.id
        assert grant.connection_ref == str(profile_id)
        assert child.metadata_json and re.fullmatch(
            r"[a-f0-9]{64}", child.metadata_json["room_news_dispatch_digest"]
        )
        assert CLIENT_SECRET not in repr(child.metadata_json)
        assert "supplier-only text" not in repr(child.metadata_json)
