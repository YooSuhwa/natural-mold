from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from langgraph.errors import GraphBubbleUp
from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.authz.workflow_access import authorize_workflow
from app.chat_recovery.fence import current_run_fence
from app.chat_recovery.review_dispatch import before_transport
from app.exceptions import AppError
from app.models.agent_workflow import AgentWorkflowLink
from app.models.workflow import RUN_TERMINAL, Workflow, WorkflowRun
from app.tool_gateway.contracts import (
    ExecutorKind,
    PreparedCall,
    ToolCallContext,
    ToolDescriptor,
    ToolResult,
)
from app.tool_gateway.results import refused

if TYPE_CHECKING:
    from app.workflows.chat_tool import WorkflowToolSpec


async def _find_or_start(
    db: AsyncSession,
    context: OrgContext,
    spec: WorkflowToolSpec,
    inputs: dict[str, Any],
    *,
    conversation_id: uuid.UUID,
    tool_call_id: str,
    conversation_run_id: uuid.UUID | None,
    read_only: bool,
) -> WorkflowRun | None:
    from app.services import audit_service
    from app.workflows import runner

    workflow_id = spec.workflow_id
    if spec.agent_id is not None:
        link = await db.get(AgentWorkflowLink, (spec.agent_id, workflow_id))
        if link is None or link.link_status != "active":
            raise AppError("WORKFLOW_TOOL_DETACHED", "에이전트에 연결된 워크플로가 아닙니다.")
    await authorize_workflow(db, context, workflow_id, "can_run")
    existing = await db.scalar(
        select(WorkflowRun).where(
            WorkflowRun.parent_conversation_id == conversation_id,
            WorkflowRun.parent_tool_call_id == tool_call_id,
            private_scope_predicate(WorkflowRun, context),
        )
    )
    if existing is not None:
        fence = current_run_fence()
        allowed_parents = {conversation_run_id}
        if fence and fence.chat_resume and fence.resume_parent:
            allowed_parents.add(fence.resume_parent)
        if (
            existing.workflow_id != workflow_id
            or not await runner.started_with(db, context, existing, inputs)
            or existing.started_from != "chat_tool"
            or existing.parent_conversation_run_id not in allowed_parents
        ):
            raise AppError("WORKFLOW_CALL_CHANGED", "기존 실행과 요청이 다릅니다.")
        return existing
    if read_only:
        return None
    workflow = await db.get(Workflow, workflow_id, populate_existing=True)
    if not workflow or (
        spec.published_version_no is not None
        and workflow.published_version_no != spec.published_version_no
    ):
        raise AppError("WORKFLOW_VERSION_CHANGED", "게시된 워크플로 버전이 바뀌었습니다.")
    await before_transport()
    run = await runner.start_run(
        db,
        context,
        workflow_id,
        inputs,
        parent={
            "started_from": "chat_tool",
            "parent_conversation_id": conversation_id,
            "parent_tool_call_id": tool_call_id,
            "parent_conversation_run_id": conversation_run_id,
        },
    )
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=context.user_id,
        owner_user_id=context.user_id,
        action=runner.RUN_STARTED,
        target_type="workflow_run",
        target_id=run.id,
        target_owner_user_id=context.user_id,
        outcome="success",
        metadata={
            "workflow_id": str(workflow_id),
            "version_id": str(run.version_id),
            "started_from": "chat_tool",
            "parent_conversation_id": str(conversation_id),
            "parent_conversation_run_id": str(conversation_run_id) if conversation_run_id else None,
        },
    )
    await db.commit()
    return run


@dataclass(frozen=True, slots=True)
class WorkflowExecutor:
    tool: ToolDescriptor
    spec: WorkflowToolSpec
    context: OrgContext
    conversation_id: uuid.UUID
    conversation_run_id: uuid.UUID | None

    @property
    def kind(self) -> ExecutorKind:
        return "workflow"

    async def describe(self, ctx: ToolCallContext) -> tuple[ToolDescriptor, ...]:
        return (self.tool,)

    async def invoke(
        self, ctx: ToolCallContext, call: PreparedCall, account: Any, *, deadline: float
    ) -> ToolResult:
        result = await self._invoke(ctx, call, deadline=deadline, read_only=False)
        if result is None:
            raise RuntimeError("missing_workflow_result")
        return result

    async def read_existing(
        self, ctx: ToolCallContext, call: PreparedCall, *, deadline: float
    ) -> ToolResult | None:
        return await self._invoke(ctx, call, deadline=deadline, read_only=True)

    async def _invoke(
        self, ctx: ToolCallContext, call: PreparedCall, *, deadline: float, read_only: bool
    ) -> ToolResult | None:
        if (
            ctx.tenant_id != str(self.context.tenant_id)
            or ctx.org_id != str(self.context.org_id)
            or ctx.user_id != str(self.context.user_id)
            or ctx.conversation_id != str(self.conversation_id)
        ):
            return refused("tool_blocked")
        try:
            async with asyncio.timeout_at(deadline):
                result = await self._resolve(
                    call.call_id, dict(call.arguments), read_only=read_only
                )
        except GraphBubbleUp:
            raise
        except AppError as exc:
            return refused("workflow_unavailable", error_result(exc))
        except Exception:
            return ToolResult(
                "unknown",
                "워크플로 실행 여부를 확인할 수 없습니다. 실행 내역을 확인해 주세요.",
                may_have_run=True,
            )
        if result is None:
            return None
        if result.get("status") in {"failed", "cancelled", "gone"}:
            return ToolResult("tool_error", json.dumps(result, ensure_ascii=False))
        return ToolResult("success", json.dumps(result, ensure_ascii=False))

    async def run(self, tool_call_id: str, **inputs: Any) -> dict[str, Any]:
        result = await self._resolve(tool_call_id, inputs, read_only=False)
        if result is None:
            raise RuntimeError("missing_workflow_result")
        return result

    async def _resolve(
        self, tool_call_id: str, inputs: dict[str, Any], *, read_only: bool
    ) -> dict[str, Any] | None:
        from app.database import async_session, tenant_session
        from app.workflows.chat_tool import WAIT_TYPE, run_result

        values = {name: value for name, value in inputs.items() if value is not None}
        async with tenant_session(self.context, maker=async_session) as db:
            run = await _find_or_start(
                db,
                self.context,
                self.spec,
                values,
                conversation_id=self.conversation_id,
                tool_call_id=tool_call_id,
                conversation_run_id=self.conversation_run_id,
                read_only=read_only,
            )
            if run is None:
                return None
            run_id = run.id
            if run.status in RUN_TERMINAL:
                return run_result(run)
        interrupt(
            {
                "type": WAIT_TYPE,
                "workflow_run_id": str(run_id),
                "workflow_id": str(self.spec.workflow_id),
                "workflow_name": self.spec.name,
            }
        )
        async with tenant_session(self.context, maker=async_session) as db:
            current = await db.scalar(
                select(WorkflowRun).where(
                    WorkflowRun.id == run_id,
                    WorkflowRun.workflow_id == self.spec.workflow_id,
                    private_scope_predicate(WorkflowRun, self.context),
                )
            )
            return run_result(current) if current else {"status": "gone"}


def error_result(error: AppError) -> str:
    return json.dumps(
        {"status": "failed", "error": error.message, "code": error.code}, ensure_ascii=False
    )
