"""Tool approval: the effective table and conversation grants (approval-modes-plan 3.5, Q5).

The settings themselves are part of the agent's runtime policy (saved with the agent). The
effective table calls the same ``tool_modes.decide`` a run uses. Grants belong to the
conversation's owner (ownership gate after CSRF on mutations, 404 for anyone else).
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import overrides, tool_grants, tool_modes
from app.approvals.file_changes import FILE_TOOLS, asks_only_for_changes
from app.authz.agent_access import owner_context
from app.authz.agent_projection_scope import AgentLinkView, agent_link_view
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, RES, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.dependencies import (
    CurrentUser,
    get_current_user,
    get_db,
    get_org_context,
    owned_conversation,
    verify_csrf,
)
from app.error_codes import agent_not_found
from app.guardrails.policy import resolve_tool_risk
from app.guardrails.tool_risk import DEFAULT_ACTIONS
from app.schemas.tool_approval import (
    ApprovalPatch,
    ToolApprovalCell,
    ToolApprovalPart,
    ToolApprovalTool,
    ToolApprovalView,
    ToolGrantCreate,
    ToolGrantOut,
)
from app.services import agent_access_views, chat_service
from app.tools.keys import ambiguous_names, builtin_key, resolve

router = APIRouter(tags=["tool-approval"])
CONVERSATION = PRIVATE("conversations", param="conversation_id")


async def _run_agent(db: AsyncSession, context: OrgContext, agent_id: uuid.UUID):
    agent = await chat_service.get_run_agent_with_tools(db, agent_id, context)
    if agent is None:
        raise agent_not_found()
    return agent


@router.get("/api/agents/{agent_id}/tool-approval", response_model=ToolApprovalView)
@authz_policy(RES("agent", "can_view_config", param="agent_id", min_visible="can_run"))
async def get_tool_approval(
    agent_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
):
    """The settings, the company cap and every tool × path as a run decides it."""
    agent = await agent_access_views.authorized_agent(
        db, authz, context, agent_id, "can_view_config"
    )
    owner = owner_context(agent)
    links = await agent_link_view(db, agent_id, owner, context)
    return _without_hidden(await _approval_table(db, owner, agent_id), links)


def _without_hidden(table: ToolApprovalView, links: AgentLinkView) -> ToolApprovalView:
    """The table without the connections this viewer may not see."""
    prefixes = {"tool": "tool", "mcp_tool": "mcp", "skill": "skill", "agent": "agent"}
    hidden = {f"{prefixes[kind]}:{rid}" for kind, ids in links.hidden.items() for rid in ids}
    if not hidden:
        return table
    tools = [row for row in table.tools if row.key not in hidden]
    parts = [row for row in table.parts if row.key not in hidden]
    shown = {row.name for row in [*tools, *parts]}
    unnamed = hidden | {row.name for row in [*table.tools, *table.parts]} - shown
    settings = table.settings and {
        **table.settings,
        "tools": {k: v for k, v in (table.settings.get("tools") or {}).items() if k not in unnamed},
    }
    return table.model_copy(
        update={
            "tools": tools,
            "parts": parts,
            "settings": settings,
            "unresolved": [name for name in table.unresolved if name not in unnamed],
        }
    )


async def _approval_table(db, context, agent_id):
    agent = await _run_agent(db, context, agent_id)
    company = await resolve_tool_risk(db, context.tenant_id, agent.runtime_profile)
    row = await overrides.read(db, context, agent_id)
    settings = overrides.overlay(tool_grants.settings_of(agent), row)

    from typing import TypedDict

    class Availability(TypedDict, total=False):
        available: bool
        restriction: str

    def availability(mine, skill) -> Availability:
        if any(cell.kind == "hidden" for cell in mine):
            return {"available": False, "restriction": "company"}
        if skill and agent.runtime_policy is not None:
            return {"available": False, "restriction": "runtime"}
        return {"available": True}

    legacy = tool_modes.legacy_always_from(agent.middleware_configs)
    tools = await tool_grants.agent_tools(db, agent, context)
    cells = tool_modes.effective(tools, settings=settings, company=company, legacy_always=legacy)
    only_changes = {
        (builtin_key(name), path)
        for path in tool_modes.UNATTENDED_PATHS
        for name in FILE_TOOLS
        if asks_only_for_changes(
            name,
            tool_modes.ToolApprovalPlan(path, settings, company, legacy_always=legacy),
        )
    }
    refs = [ref for ref, _ in tools]
    twice = ambiguous_names(refs)
    parts = tool_grants.agent_parts(agent, context)
    shown, unresolved = tool_grants.keyed_settings(settings, refs, [ref for ref, _ in parts])
    part_cells = tool_modes.effective_parts(
        parts, settings=settings, company=company, legacy_always=legacy
    )

    def _cells(found: list[tool_modes.Effective]) -> list[ToolApprovalCell]:
        return [
            ToolApprovalCell(
                path=cell.path,
                kind=cell.kind,
                layer=cell.layer,
                reason=cell.reason,
                delivery=cell.delivery,
                rule=cell.rule.model_dump(mode="json", exclude_none=True) if cell.rule else None,
                only_changes=(cell.tool, cell.path) in only_changes,
            )
            for cell in found
        ]

    part_rows: list[ToolApprovalPart] = []
    for ref, kind in parts:
        mine = [cell for cell in part_cells if cell.tool == ref.key]
        bound = company.tool_policy(ref) if company is not None else None
        part_rows.append(
            ToolApprovalPart(
                **availability(mine, kind == "skill"),
                key=ref.key,
                name=ref.source or ref.name,
                kind=kind,  # type: ignore[arg-type]
                level=mine[0].level if kind == "skill" and mine else None,
                locked=any(cell.layer in tool_modes.COMPANY_FIXED for cell in mine),
                allowed_modes=sorted(bound.allowed) if bound and bound.allowed else None,
                cells=_cells(mine),
            )
        )
    rows: list[ToolApprovalTool] = []
    for ref, level in tools:
        mine = [cell for cell in cells if cell.tool == ref.key]
        bound = company.tool_policy(ref) if company is not None else None
        rows.append(
            ToolApprovalTool(
                **availability(mine, ref.name == "execute_in_skill"),
                key=ref.key,
                name=ref.name,
                label=ref.label,
                source=ref.source,
                level=level.value,
                locked=any(cell.layer in tool_modes.COMPANY_FIXED for cell in mine),
                allowed_modes=sorted(bound.allowed) if bound and bound.allowed else None,
                grantable=tool_modes.grantable(
                    ref, level, settings=settings, company=company, ambiguous=ref.name in twice
                ),
                cells=_cells(mine),
            )
        )
    return ToolApprovalView(
        revision=row.revision if row else 0,
        source="stored" if agent.runtime_policy is not None else "legacy_compat",
        settings=shown.model_dump(mode="json", exclude_none=True) if shown else None,
        unresolved=unresolved,
        company_actions=dict(company.actions if company else DEFAULT_ACTIONS),
        company_always_ask=sorted(company.always_ask) if company else [],
        tools=rows,
        parts=part_rows,
    )


@router.get(
    "/api/conversations/{conversation_id}/tool-grants",
    response_model=list[ToolGrantOut],
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(CONVERSATION)
async def list_tool_grants(
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    return await tool_grants.list_live(db, conversation_id)


@router.post(
    "/api/conversations/{conversation_id}/tool-grants",
    response_model=ToolGrantOut,
    status_code=201,
)
@authz_policy(CONVERSATION)
async def create_tool_grant(
    conversation_id: uuid.UUID,
    body: ToolGrantCreate,
    _csrf: None = Depends(verify_csrf),
    conversation: tool_grants.Conversation = Depends(owned_conversation),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    """Allow a tool for this conversation (within the company cap, plan Q5)."""
    if conversation.agent_id is None:
        raise agent_not_found()
    agent = await _run_agent(db, context, conversation.agent_id)
    company = await resolve_tool_risk(db, context.tenant_id, agent.runtime_profile)
    row = await tool_grants.grant(
        db, context, conversation, body.tool, agent=agent, company=company
    )
    await db.commit()
    return row


@router.delete("/api/conversations/{conversation_id}/tool-grants/{tool}", status_code=204)
@authz_policy(CONVERSATION)
async def revoke_tool_grant(
    conversation_id: uuid.UUID,
    tool: str,
    _csrf: None = Depends(verify_csrf),
    conversation: tool_grants.Conversation = Depends(owned_conversation),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> Response:
    ref = None
    if conversation.agent_id is not None:
        agent = await chat_service.get_run_agent_with_tools(db, conversation.agent_id, context)
        if agent is not None:
            tools = await tool_grants.agent_tools(db, agent, context)
            ref = resolve([item for item, _ in tools], tool)
    await tool_grants.revoke(db, context, conversation, tool, ref=ref)
    await db.commit()
    return Response(status_code=204)


def _changes(body, table):
    from pydantic import ValidationError

    from app.agent_runtime.runtime_policy import ToolApprovalPathsV1, ToolApprovalToolV1

    rows = {r.key: r for r in [*table.tools, *table.parts]}
    changes = {}
    invalid = HTTPException(422, "확인할 도구와 조건을 다시 선택해 주세요.")
    for change in body.changes:
        key, mode = change.key, change.mode
        if key in changes or (mode != "when" and change.rule is not None):
            raise invalid
        if key.startswith("path:"):
            if key[5:] not in ToolApprovalPathsV1.model_fields or mode not in (
                "auto",
                "ask_all",
                None,
            ):
                raise invalid
            changes[key] = mode
            continue
        target = rows.get(key)
        if target is None:
            if mode is None and key in table.unresolved:
                changes[key] = None
                continue
            raise invalid
        if mode is not None and (
            not target.available
            or target.locked
            and mode != "always"
            or target.allowed_modes
            and mode not in target.allowed_modes
        ):
            raise invalid
        try:
            changes[key] = (
                None
                if mode is None
                else ToolApprovalToolV1.model_validate(
                    {"mode": mode, "rule": change.rule}
                ).model_dump(mode="json", exclude_none=True)
            )
        except ValidationError:
            raise invalid from None
        if (
            isinstance(target, ToolApprovalTool)
            and target.name != key
            and target.name not in rows
            and sum(r.name == target.name for r in table.tools) == 1
        ):
            changes[target.name] = None
    return changes


@router.patch("/api/agents/{agent_id}/tool-approval", response_model=ToolApprovalView)
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def patch_tool_approval(
    agent_id: uuid.UUID,
    body: ApprovalPatch,
    if_match: str | None = Header(None),
    _csrf: None = Depends(verify_csrf),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
):
    from pydantic import ValidationError

    from app.approvals.execution_access import lock_approval_agent
    from app.services.agent_update_service import _tool_approval_changed

    agent = await lock_approval_agent(db, authz, context, agent_id)
    before = await _approval_table(db, context, agent_id)
    if if_match != f'"{before.revision}"':
        raise HTTPException(412, "다른 곳에서 설정을 변경했습니다. 최신 설정을 확인해 주세요.")
    await overrides.write(
        db, context, agent_id, await overrides.read(db, context, agent_id), _changes(body, before)
    )
    try:
        after = await _approval_table(db, context, agent_id)
    except ValidationError:
        raise HTTPException(422, "확인 조건을 다시 확인해 주세요.") from None
    await _tool_approval_changed(db, agent, context, before.settings, after.settings)
    await db.commit()
    return _without_hidden(after, await agent_link_view(db, agent_id, context, context))
