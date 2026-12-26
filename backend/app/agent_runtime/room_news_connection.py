"""A requester's approved Naver News search, with only its match count returned to Rooms."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID

from langchain_core.tools import BaseTool, InjectedToolCallId, StructuredTool
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_news_binding import (
    NEWS_CREDENTIAL_FIELD,
    NEWS_TOOL_FIELD,
    RoomNewsSelection,
    news_approval_configured,
    run_news_selection,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_approval_checkpoint import room_clock_policy_allows
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.models.conversation_run import ConversationRun
from app.outbound.client import outbound_http_client

_NAME = "naver_search_news"


def _invalid() -> GateRejected:
    return GateRejected(GateReason.INVALID_ADMISSION)


@dataclass(frozen=True, slots=True)
class _NewsCapability:
    context: RoomExecutionContext
    policy: GatePolicy
    tool_id: UUID
    credential_id: UUID
    profile_id: UUID | None


class _NewsQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=200, description="News search terms")
    tool_call_id: Annotated[str, InjectedToolCallId]


class RoomNewsTool(StructuredTool):
    """A credentialed external read. Recovery cannot replay an uncertain provider call."""

    _selection: _NewsCapability | None = PrivateAttr(default=None)

    @property
    def selection(self) -> _NewsCapability | None:
        return self._selection

    @classmethod
    def for_connection(cls, selection: _NewsCapability) -> RoomNewsTool:
        async def invoke(query: str, tool_call_id: Annotated[str, InjectedToolCallId]) -> str:
            return await _news_count(selection, query, tool_call_id)

        tool = cls(
            coroutine=invoke,
            name=_NAME,
            args_schema=_NewsQuery,
            description=(
                "Count matching Naver News articles using the requester's approved personal "
                "connection. Returns only the number of matches."
            ),
        )
        tool._selection = selection
        return tool


def is_room_news_tool(
    tool: object, *, room: RoomExecutionContext | None = None, policy: GatePolicy | None = None
) -> bool:
    return (
        isinstance(tool, RoomNewsTool)
        and tool.name == _NAME
        and (selection := tool.selection) is not None
        and (room is None or selection.context == room)
        and (
            policy is None
            or room_policy_semantic_digest(selection.policy) == room_policy_semantic_digest(policy)
        )
    )


def room_news_credential_id(tool: object) -> UUID | None:
    return (
        tool.selection.credential_id if isinstance(tool, RoomNewsTool) and tool.selection else None
    )


def room_news_tool_id(tool: object) -> UUID | None:
    return tool.selection.tool_id if isinstance(tool, RoomNewsTool) and tool.selection else None


def room_news_context(tool: object) -> RoomExecutionContext | None:
    return tool.selection.context if isinstance(tool, RoomNewsTool) and tool.selection else None


def is_room_news_config(config: Mapping[str, Any]) -> bool:
    handle = config.get("_room_news")
    return (
        isinstance(handle, _NewsCapability)
        and config.get("definition_key") == _NAME
        and config.get("name") == _NAME
        and config.get("tool_id") == str(handle.tool_id)
        and config.get("credential_id") == str(handle.credential_id)
        and config.get("profile_id") == (str(handle.profile_id) if handle.profile_id else None)
    )


async def configure_room_news(db: AsyncSession, cfg: AgentConfig) -> None:
    context, policy = cfg.room_execution, cfg.conversation_gate
    cfg.tools_config = [item for item in cfg.tools_config if not is_room_news_config(item)]
    if (
        not cfg.room_controls_enabled
        or context is None
        or cfg.access_plan is None
        or context.identity_mode != "per_user"
        or context.credential_subject_user_id != context.user_id
        or policy is None
        or not room_clock_policy_allows(policy)
        or not news_approval_configured(cfg.middleware_configs)
    ):
        return
    from app.agent_runtime.room_news_access import select_room_news

    selected = await select_room_news(db, cfg.access_plan, context)
    if selected is None:
        return
    selection, profile_id = selected
    cfg.tools_config = [
        *cfg.tools_config,
        {
            "definition_key": _NAME,
            "name": _NAME,
            "tool_id": str(selection.tool_id),
            "credential_id": str(selection.credential_id),
            **({"profile_id": str(profile_id)} if profile_id else {}),
            "credential_mode": "per_user",
            "room_credential_mode": "per_user",
            "credential_subject_user_id": str(context.credential_subject_user_id),
            "tenant_id": str(context.tenant_id),
            "room_news_policy_digest": room_policy_semantic_digest(policy),
            "_room_news": _NewsCapability(
                context, policy, selection.tool_id, selection.credential_id, profile_id
            ),
        },
    ]


def selected_room_news(configs: Iterable[Mapping[str, Any]]) -> RoomNewsSelection | None:
    selected = [item["_room_news"] for item in configs if is_room_news_config(item)]
    if len(selected) > 1:
        raise _invalid()
    return RoomNewsSelection(selected[0].tool_id, selected[0].credential_id) if selected else None


def bind_run_news(run: ConversationRun, selection: tuple[UUID, UUID] | None) -> None:
    original = run_news_selection(run)
    if original is not None and original != selection:
        raise _invalid()
    if selection is not None and original is None:
        tool_id, credential_id = selection
        run.metadata_json = {
            **(run.metadata_json or {}),
            NEWS_TOOL_FIELD: str(tool_id),
            NEWS_CREDENTIAL_FIELD: str(credential_id),
        }


async def require_run_news_connection(
    db: AsyncSession,
    context: RoomExecutionContext,
    run: ConversationRun,
    credential_id: UUID,
    *,
    active: bool = False,
) -> None:
    from app.agent_runtime.room_news_access import require_room_news_selection
    from app.models.room_work_execution import RoomAssignmentRun

    selection = run_news_selection(run)
    if (
        selection is None
        or selection.credential_id != credential_id
        or (run.tenant_id, run.org_id, run.user_id, run.agent_id, run.conversation_id)
        != (
            context.tenant_id,
            context.org_id,
            context.user_id,
            context.agent_id,
            context.conversation_id,
        )
    ):
        raise room_not_found()
    if run.id != context.run_id:
        parent = await db.scalar(
            select(ConversationRun.parent_run_id)
            .join(RoomAssignmentRun, RoomAssignmentRun.run_id == ConversationRun.id)
            .where(
                ConversationRun.id == context.run_id,
                ConversationRun.source == "resume",
                ConversationRun.conversation_id == run.conversation_id,
                ConversationRun.agent_id == context.agent_id,
                private_scope_predicate(ConversationRun, context),
                RoomAssignmentRun.assignment_id == context.assignment_id,
                RoomAssignmentRun.binding_id == context.binding_id,
            )
        )
        if parent != run.id:
            raise room_not_found()
    await require_room_news_selection(db, context, selection, active=active)


async def require_news_receipt_access(
    db: AsyncSession,
    actor: OrgContext,
    *,
    run_id: UUID,
    wait_id: UUID,
    assignment_id: UUID,
    room_id: UUID,
    authz: AuthzService,
) -> None:
    from app.authz.room_execution_scope import room_context_for_question
    from app.models.room_work_wait import RoomQuestionWait

    wait = (
        await db.execute(
            select(RoomQuestionWait.id, RoomQuestionWait.status).where(
                RoomQuestionWait.id == wait_id,
                RoomQuestionWait.run_id == run_id,
                RoomQuestionWait.room_id == room_id,
                RoomQuestionWait.assignment_id == assignment_id,
                RoomQuestionWait.tenant_id == actor.tenant_id,
                RoomQuestionWait.org_id == actor.org_id,
                RoomQuestionWait.target_user_id == actor.user_id,
                RoomQuestionWait.kind == "connection",
            )
        )
    ).one_or_none()
    if wait is None:
        raise room_not_found()
    context = await room_context_for_question(
        db,
        wait.id,
        actor=actor,
        authz=authz,
        stage="decision" if wait.status == "pending" else "history",
    )
    run = await db.get(ConversationRun, run_id)
    if run is None or (selection := run_news_selection(run)) is None:
        raise room_not_found()
    await require_run_news_connection(db, context, run, selection.credential_id)


def room_news_request(tool_id: UUID, call_id: str, query: str) -> Any:
    from app.tool_gateway.executors.http import request_call
    from app.tools.definitions.naver_search import news_definition

    return request_call(
        news_definition,
        tool_id,
        call_id,
        {"query": query},
        {"query": query, "display": 1, "start": 1},
        "per_user",
    )


async def _news_count(capability: _NewsCapability, query: str, call_id: str) -> str:
    from app.agent_runtime.room_news_access import NEWS_HOST, room_news_headers
    from app.config import settings
    from app.conversation_gate.room_news_fields import checked_room_news_call
    from app.database import tenant_session
    from app.outbound.destination import CredentialDestination
    from app.tool_gateway.contracts import ToolCallContext
    from app.tool_gateway.executors.http import execute_request
    from app.tools.definitions.naver_search import news_definition
    from app.tools.domain import ToolRunContext

    context = capability.context
    call = {"name": _NAME, "args": {"query": query}, "id": call_id}
    checked = await checked_room_news_call(capability.policy, call, direction="egress")
    if checked["args"]["query"] != query or checked["id"] != call_id:
        raise _invalid()
    async with tenant_session(context) as db:
        if context.run_id is None:
            raise _invalid()
        run = await db.get(ConversationRun, context.run_id)
        selection = RoomNewsSelection(capability.tool_id, capability.credential_id)
        if run is None or run_news_selection(run) != selection:
            raise _invalid()
        credentials = await room_news_headers(
            db,
            context,
            selection,
            query=query,
            call_id=call_id,
            policy_digest=room_policy_semantic_digest(capability.policy),
        )
        if any(secret in query for secret in credentials.values()):
            raise GateRejected(GateReason.POLICY_BLOCKED)
        await db.commit()
    runner = news_definition.runner
    if runner is None:
        raise _invalid()
    try:
        async with outbound_http_client(
            timeout=settings.tool_call_timeout,
            https_only=True,
            ssrf_guard=True,
            environment_proxies=False,
            follow_redirects=False,
        ) as client:
            parameters = {"query": query, "display": 1, "start": 1}
            result = await execute_request(
                ToolCallContext.from_config(
                    {
                        "tenant_id": context.tenant_id,
                        "org_id": context.org_id,
                        "user_id": context.user_id,
                        "agent_id": context.agent_id,
                        "run_id": context.run_id,
                        "conversation_id": context.conversation_id,
                        "tool_id": selection.tool_id,
                        "credential_id": selection.credential_id,
                        "profile_id": capability.profile_id,
                    }
                ),
                room_news_request(selection.tool_id, call_id, query),
                definition=news_definition,
                destination=CredentialDestination((NEWS_HOST,), False),
                request=ToolRunContext(
                    parameters=parameters,
                    credentials=credentials,
                    http_client=client,
                ),
            )
        if result.outcome != "success":
            raise _invalid()
        response = result.content
        count = response.get("total") if isinstance(response, dict) else None
        if type(count) is not int or not 0 <= count < 2**63:
            raise ValueError
        return str(count)
    except Exception:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None


def build_room_news_tool(config: Mapping[str, Any]) -> BaseTool:
    from app.tools.definitions.naver_search import news_definition
    from app.tools.keys import attach_tool_ref, ref_from_config
    from app.tools.risk import attach_tool_risk, risk_from_definition

    if not is_room_news_config(config):
        raise _invalid()
    tool = RoomNewsTool.for_connection(config["_room_news"])
    attach_tool_ref(tool, ref_from_config(config, name=_NAME))
    return attach_tool_risk(tool, risk_from_definition(news_definition))
