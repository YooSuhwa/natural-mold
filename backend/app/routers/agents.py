from __future__ import annotations

import asyncio
import uuid
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app import dependencies
from app.agent_runtime.middleware_registry import get_middleware_registry
from app.agent_runtime.runtime_policy import resolve_runtime_policy
from app.authz.agent_access import owner_context
from app.authz.agent_delegations import commit_and_apply
from app.authz.agent_lifecycle_scope import (
    AgentLifecycleAuthorization,
    authorize_agent_lifecycle,
)
from app.authz.agent_projection_scope import leave_out_hidden
from app.authz.org_context import OrgContext
from app.authz.policies import CANDIDATES, CAP, CATALOG, GOVERNANCE, RES, authz_policy
from app.authz.resource_lifecycle import on_resource_created
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.config import settings
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.error_codes import agent_not_found, image_not_found
from app.exceptions import AppError
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.schemas.agent import (
    AgentBrief,
    AgentCreate,
    AgentImageUploadResponse,
    AgentResponse,
    AgentUpdate,
    McpToolBrief,
    ToolBrief,
    ToolManifestPreview,
)
from app.schemas.agent_access import (
    AgentDetail,
    AgentListItem,
    AgentRunnerView,
    AgentSummaryItem,
    OwnerOnlyModelsResponse,
)
from app.schemas.agent_lifecycle import (
    AgentLifecycleMetadataResponse,
    AgentPurgeReceiptResponse,
    AgentPurgeRequest,
    AgentRestoreResponse,
)
from app.schemas.office_appearance import AgentOfficeAppearance, SaveOfficeAppearance
from app.schemas.prompt_preview import PreviewInput, PreviewOutput
from app.schemas.skill import SkillBrief
from app.schemas.workflow import AgentWorkflowTool, AgentWorkflowToolsUpdate
from app.services import (
    agent_access_views,
    agent_service,
    audit_service,
    chat_service,
    office_appearance,
)
from app.services import agent_avatar_upload as avatar_upload
from app.services.agent_execution_owner import notify_local_owner
from app.services.agent_image_paths import (
    resolve_agent_image_path,
    visible_agent_image_url,
)
from app.services.agent_lifecycle import archive_agent, list_archived_agents, restore_agent
from app.services.agent_purge_service import purge_agent
from app.services.agent_purge_types import AgentPurgeCommand
from app.services.agent_update_service import linked_targets
from app.services.conversation_run_worker import get_run_task_registry
from app.services.image_preview import get_or_create_image_preview_async
from app.services.model_service import owner_only_models
from app.services.prompt_preview import preview
from app.services.tenants.versioning import etag, require_current_version
from app.services.tool_manifest_preview import tool_manifest_preview
from app.team.settings import TeamPolicy, TeamPolicyView, read_policy, save_policy
from app.tools.registry import registry as tool_registry
from app.workflows import chat_tool as workflow_chat_tool

router = APIRouter(prefix="/api/agents", tags=["agents"])
middleware_router = APIRouter(tags=["middlewares"])


def _require_standard_profile(agent: Agent, *, image: bool = False) -> None:
    """히든 런타임 에이전트(skill builder 등)는 변조 불가 — enumeration-safe 404.

    404로 통일해 존재 여부 oracle을 만들지 않는다 (없음/숨김 응답 동일).
    GET 단건은 빌더 챗 서피스가 에이전트 메타를 읽어야 하므로 막지 않는다.
    """
    if agent.runtime_profile != AGENT_RUNTIME_PROFILE_STANDARD:
        raise image_not_found() if image else agent_not_found()


def _tool_icon_id(definition_key: str) -> str | None:
    """도구 registry 정의에서 icon_id를 해석. Tool ORM에는 icon_id 컬럼이 없고
    definition_key → 메모리 registry 정의가 ground truth다."""
    definition = tool_registry.get(definition_key)
    return definition.icon_id if definition is not None else None


def _agent_to_response(agent: Agent) -> AgentResponse:
    """Convert Agent model to AgentResponse with tool configs."""
    resolved_runtime_policy = resolve_runtime_policy(agent.runtime_policy)
    fallback_ids: list[uuid.UUID] = []
    if agent.model_fallback_list:
        for raw in agent.model_fallback_list:
            try:
                fallback_ids.append(uuid.UUID(str(raw)))
            except (TypeError, ValueError):
                continue
    return AgentResponse(
        id=agent.id,
        runtime_name=agent.runtime_name,
        identity_mode=agent.identity_mode,
        name=agent.name,
        description=agent.description,
        system_prompt=agent.system_prompt,
        model=agent.model if agent.model is not None else None,
        tools=[
            ToolBrief(
                id=link.tool.id,
                pinned=bool(link.pinned),
                call_name=link.call_name if settings.tool_call_names_stored else None,
                name=link.tool.name,
                icon_id=_tool_icon_id(link.tool.definition_key),
            )
            for link in agent.tool_links
        ],
        mcp_tools=[
            McpToolBrief(
                id=link.mcp_tool.id,
                unsupported_stdio=bool(link.mcp_tool.unsupported_stdio),
                pinned=bool(link.pinned),
                call_name=link.call_name if settings.tool_call_names_stored else None,
                name=link.mcp_tool.name,
                server_id=link.mcp_tool.server_id,
            )
            for link in agent.mcp_tool_links
        ],
        skills=[
            SkillBrief(
                id=link.skill_id,
                name=link.skill.name,
                slug=link.skill.slug,
                kind=cast(Literal["text", "package"], link.skill.kind),
                description=link.skill.description,
            )
            for link in agent.skill_links
        ],
        sub_agents=[
            AgentBrief(
                id=link.sub_agent.id,
                name=link.sub_agent.name,
                description=link.sub_agent.description,
                image_url=visible_agent_image_url(link.sub_agent),
            )
            for link in agent.sub_agent_links
        ],
        required_link_ids=[target for link, target in linked_targets(agent) if link.required],
        middleware_configs=agent.middleware_configs or [],
        runtime_policy=(
            resolved_runtime_policy.effective if agent.runtime_policy is not None else None
        ),
        runtime_policy_effective=resolved_runtime_policy.effective,
        runtime_policy_source=resolved_runtime_policy.source,
        status=agent.status,
        is_favorite=agent.is_favorite,
        model_params=agent.model_params,
        opener_questions=agent.opener_questions,
        model_fallback_ids=fallback_ids,
        image_url=visible_agent_image_url(agent),
        image_source=agent.image_source,
        image_appearance_version=agent.image_appearance_version,
        image_capture_version=agent.image_capture_version,
        template_id=agent.template_id,
        created_at=agent.created_at,
        updated_at=agent.updated_at,
        last_used_at=getattr(agent, "_last_used_at", None),
        unread_count=getattr(agent, "_unread_count", 0),
        tool_manifest_prompt_active=bool(settings.tool_manifest_prompt_enabled),
    )


async def _scoped_agent_response(
    db: AsyncSession, agent_id: uuid.UUID, context: OrgContext
) -> AgentResponse:
    presentation = await agent_service.get_agent_projection(db, agent_id, context)
    if presentation is None:
        raise agent_not_found()
    return _agent_to_response(presentation.agent).model_copy(
        update={"unread_count": presentation.unread_count}
    )


async def _present(
    db: AsyncSession,
    authz: AuthzService,
    context: OrgContext,
    agent_id: uuid.UUID,
    response: Response,
) -> AgentDetail:
    """The agent, with the ``ETag`` that a save sends back as ``If-Match``."""
    detail = await agent_access_views.present_agent(
        db, authz, context, agent_id, _agent_to_response
    )
    if not isinstance(detail, AgentRunnerView):
        response.headers["ETag"] = etag(detail.updated_at)
    return detail


@router.get("", response_model=list[AgentListItem])
@authz_policy(CANDIDATES("agent", "can_run"))
async def list_agents(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
):
    agents = await agent_service.list_agents(db, context)
    if authz.mode == "legacy":
        return [_agent_to_response(a) for a in agents]
    return await agent_access_views.list_agent_views(db, authz, context, agents, _agent_to_response)


@router.get("/summary", response_model=list[AgentSummaryItem])
@authz_policy(CANDIDATES("agent", "can_run"))
async def list_agent_summaries(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
):
    summaries = await agent_service.list_agent_summaries(db, context)
    if authz.mode == "legacy":
        return summaries
    return await agent_access_views.list_summary_views(db, authz, context, summaries)


@router.get("/archived", response_model=list[AgentLifecycleMetadataResponse])
@authz_policy(GOVERNANCE)
async def list_archived_agent_metadata(
    db: AsyncSession = Depends(dependencies.get_company_db),
    user: CurrentUser = Depends(get_current_user),
) -> list[AgentLifecycleMetadataResponse]:
    return await list_archived_agents(db, user)


@router.post("/prompt-preview", response_model=PreviewOutput)
@authz_policy(GOVERNANCE)
async def post_prompt_preview(
    body: PreviewInput,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> PreviewOutput:
    saved = None
    if body.agent_id:
        await agent_access_views.authorized_agent(db, authz, context, body.agent_id, "can_edit")
        saved = await chat_service.get_run_agent_with_tools(db, body.agent_id, context)
        if not saved:
            raise agent_not_found()
        _require_standard_profile(saved)
        await leave_out_hidden(db, saved, owner_context(saved), context)
    else:
        await authz.require_cap(context, "cap_create_agent", legacy=True)
    with db.no_autoflush:
        return await preview(db, authz, context, body, saved)


@router.post("", response_model=AgentDetail, status_code=201)
@authz_policy(CAP("cap_create_agent"))
async def create_agent(
    data: AgentCreate,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    await authz.require_cap(context, "cap_create_agent", legacy=True)
    agent = await agent_service.create_agent(db, data, context)
    await audit_service.record_self_event(
        db,
        user,
        action="agent.create",
        target_type="agent",
        target_id=agent.id,
        target_name=agent.name,
        request=request,
        metadata={
            "model_id": str(data.model_id),
            "tool_count": len(data.tool_ids),
            "mcp_tool_count": len(data.mcp_tool_ids),
            "skill_count": len(data.skill_ids),
            "sub_agent_count": len(data.sub_agent_ids),
            "system_prompt_changed": True,
        },
    )
    created = await on_resource_created(db, agent, mode=authz.mode)
    await commit_and_apply(db, authz, created)
    return await _present(db, authz, context, agent.id, response)


@router.get("/creation-access", status_code=204)
@authz_policy(CAP("cap_create_agent"))
async def agent_creation_access(
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> Response:
    await authz.require_cap(context, "cap_create_agent", legacy=True)
    return Response(status_code=204, headers={"Cache-Control": "private, no-store"})


@router.get("/{agent_id}", response_model=AgentDetail)
@authz_policy(RES("agent", "can_run", param="agent_id", min_visible="can_run"))
async def get_agent(
    agent_id: uuid.UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
):
    return await _present(db, authz, context, agent_id, response)


@router.get("/{agent_id}/owner-only-models", response_model=OwnerOnlyModelsResponse)
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def get_owner_only_models(
    agent_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
):
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_edit")
    _require_standard_profile(agent)
    model_ids, fallback_ids = await owner_only_models(db, agent, context, authz)
    return OwnerOnlyModelsResponse(model_ids=model_ids, fallback_ids=fallback_ids)


@router.put("/{agent_id}", response_model=AgentDetail)
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def update_agent(
    agent_id: uuid.UUID,
    data: AgentUpdate,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_edit")
    _require_standard_profile(agent)
    updated = await agent_service.update_agent(
        db,
        agent,
        data,
        context=context,
        expected_version=request.headers.get("If-Match"),
        keep_unseen=True,
    )
    changed_fields = sorted(data.model_fields_set - {"system_prompt"})
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        actor_email_snapshot=user.email,
        owner_user_id=updated.user_id,
        owner_email_snapshot=user.email if updated.user_id == user.id else None,
        action="agent.update",
        target_type="agent",
        target_id=updated.id,
        target_name_snapshot=updated.name,
        target_owner_user_id=updated.user_id,
        outcome="success",
        request=request,
        metadata={
            "changed_fields": changed_fields,
            "system_prompt_changed": "system_prompt" in data.model_fields_set,
        },
    )
    await commit_and_apply(db, authz)
    return await _present(db, authz, context, updated.id, response)


@router.patch("/{agent_id}/favorite", response_model=AgentDetail)
@authz_policy(RES("agent", "can_run", param="agent_id", min_visible="can_run"))
async def toggle_favorite(
    agent_id: uuid.UUID,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_run")
    _require_standard_profile(agent)
    updated, favorite = await agent_access_views.toggle_favorite(db, context, agent)
    await audit_service.record_self_event(
        db,
        user,
        action="agent.favorite",
        target_type="agent",
        target_id=updated.id,
        target_name=updated.name,
        request=request,
        metadata={"is_favorite": favorite},
    )
    await db.commit()
    return await _present(db, authz, context, updated.id, response)


@router.delete("/{agent_id}", status_code=204)
@authz_policy(GOVERNANCE)
async def delete_agent(
    agent_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> None:
    try:
        await authorize_agent_lifecycle(
            db,
            user,
            AgentLifecycleAuthorization(agent_id=agent_id, action="archive", context=context),
        )
    except AppError as error:
        if error.code != "AGENT_LIFECYCLE_PERMISSION_REQUIRED":
            raise
        raise agent_not_found() from error
    result = await archive_agent(db, user, agent_id)
    await commit_and_apply(db)
    registry = get_run_task_registry()
    for intent in result.cancel_intents:
        notify_local_owner(intent, registry)
    if result.disabled_trigger_ids:
        from app.scheduler import remove_trigger_job

        for trigger_id in result.disabled_trigger_ids:
            await asyncio.to_thread(remove_trigger_job, trigger_id)


@router.post("/{agent_id}/restore", response_model=AgentRestoreResponse)
@authz_policy(GOVERNANCE)
async def restore_archived_agent(
    agent_id: uuid.UUID,
    _csrf: None = Depends(verify_csrf),
    db: AsyncSession = Depends(dependencies.get_company_db),
    user: CurrentUser = Depends(get_current_user),
) -> AgentRestoreResponse:
    response = await restore_agent(db, user, agent_id)
    await db.commit()
    return response


@router.post("/{agent_id}/purge", response_model=AgentPurgeReceiptResponse)
@authz_policy(GOVERNANCE)
async def purge_archived_agent(
    agent_id: uuid.UUID,
    data: AgentPurgeRequest,
    response: Response,
    _csrf: None = Depends(verify_csrf),
    db: AsyncSession = Depends(dependencies.get_company_db),
    user: CurrentUser = Depends(get_current_user),
) -> AgentPurgeReceiptResponse:
    receipt = await purge_agent(
        AgentPurgeCommand(
            db=db,
            actor=user,
            agent_id=agent_id,
            confirmation_name=data.confirmation_name,
        )
    )
    response.status_code = 200 if receipt.state == "completed" else 202
    return receipt


@router.get("/{agent_id}/workflow-tools", response_model=list[AgentWorkflowTool])
@authz_policy(RES("agent", "can_run", param="agent_id", min_visible="can_run"))
async def list_agent_workflow_tools(
    agent_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
):
    """Published workflows this agent may call in chat (workflow-tool-plan 3.1)."""
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_run")
    _require_standard_profile(agent)
    return [
        AgentWorkflowTool(**vars(link))
        for link in await workflow_chat_tool.list_links(db, context, agent.id)
    ]


@router.get("/{agent_id}/tool-manifest-preview", response_model=ToolManifestPreview)
@authz_policy(RES("agent", "can_view_config", param="agent_id", min_visible="can_run"))
async def get_tool_manifest_preview(
    agent_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> ToolManifestPreview:
    """The tool information block a chat run the viewer starts now would attach (4-4):
    for whoever may read the agent's settings, computed with their connections."""
    await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_view_config")
    agent = await chat_service.get_run_agent_with_tools(db, agent_id, context)
    if agent is None:
        raise agent_not_found()
    await leave_out_hidden(db, agent, owner_context(agent), context)
    return ToolManifestPreview(prompt=await tool_manifest_preview(db, agent, context, authz))


@router.put("/{agent_id}/workflow-tools", response_model=list[AgentWorkflowTool])
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def set_agent_workflow_tools(
    agent_id: uuid.UUID,
    body: AgentWorkflowToolsUpdate,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    """Replace them; each must be the person's published workflow (owners only, T6)."""
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_edit")
    _require_standard_profile(agent)
    links = await workflow_chat_tool.set_links(db, context, agent.id, body.workflow_ids)
    await db.commit()
    return [AgentWorkflowTool(**vars(link)) for link in links]


@router.put("/{agent_id}/image", response_model=AgentImageUploadResponse)
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def upload_agent_image(
    agent_id: uuid.UUID,
    request: Request,
    response: Response,
    file: UploadFile = File(),
    appearance_version: int = Form(ge=0, lt=2_147_483_647),
    capture_version: int = Form(ge=1, lt=2_147_483_647),
    replace_generated: bool = Form(False),
    source_room_id: uuid.UUID | None = Form(None),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> AgentImageUploadResponse:
    response.headers["Cache-Control"] = "private, no-store"
    avatar_upload.require_upload_enabled()
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_edit")
    _require_standard_profile(agent)
    if_match = request.headers.get("If-Match")
    require_current_version(agent.updated_at, if_match)
    avatar_upload.require_capture_version(capture_version)
    contents = await avatar_upload.validated_png(file)
    if source_room_id is not None:
        await office_appearance.require_room_write(db, context, authz, source_room_id, agent_id)
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_edit")
    _require_standard_profile(agent)
    return await avatar_upload.replace_agent_image(
        db,
        agent.id,
        agent.tenant_id,
        contents,
        if_match=if_match,
        appearance_version=appearance_version,
        capture_version=capture_version,
        replace_generated=replace_generated,
    )


@router.get("/{agent_id}/appearance")
@authz_policy(RES("agent", "can_run", param="agent_id", min_visible="can_run"))
async def read_agent_appearance(
    agent_id: uuid.UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> AgentOfficeAppearance:
    response.headers["Cache-Control"] = "private, no-store"
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_run")
    _require_standard_profile(agent)
    return await office_appearance.read_agent(db, context, authz, agent)


@router.put("/{agent_id}/appearance")
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def save_agent_appearance(
    agent_id: uuid.UUID,
    body: SaveOfficeAppearance,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> AgentOfficeAppearance:
    response.headers["Cache-Control"] = "private, no-store"
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_edit")
    _require_standard_profile(agent)
    return await office_appearance.save_agent(db, agent, body)


@router.get("/{agent_id}/image")
@authz_policy(RES("agent", "can_run", param="agent_id", min_visible="can_run"))
async def get_agent_image(
    agent_id: uuid.UUID,
    variant: Literal["original", "preview"] = Query("original"),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
):
    agent = await agent_access_views.authorized_agent(
        db, authz, context, agent_id, "can_run", not_found=image_not_found()
    )
    _require_standard_profile(agent, image=True)
    target = resolve_agent_image_path(
        agent.image_path, agent_id=agent.id, image_source=agent.image_source
    )
    if target is None:
        return Response(status_code=204)
    if variant == "preview":
        preview = await get_or_create_image_preview_async(
            target,
            cache_dir=target.parent / ".previews",
            cache_name=f"agent-{agent.id}",
        )
        if preview is not None:
            return FileResponse(
                preview,
                media_type="image/webp",
            )
    media_map = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
    media = media_map.get(target.suffix, "image/png")
    return FileResponse(str(target), media_type=media)


@middleware_router.get("/api/middlewares")
@authz_policy(CATALOG)
async def list_middlewares() -> list[dict[str, Any]]:
    """Return the available middleware catalog.

    deepagents가 자동 추가하는 빌트인 미들웨어는 제외한다.
    """
    return get_middleware_registry(exclude_builtin=True)


@router.get("/{agent_id}/team-policy")
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def get_team_policy(
    agent_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> TeamPolicyView:
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_edit")
    _require_standard_profile(agent)
    if (
        agent.user_id != context.user_id
        or agent.org_id != context.org_id
        or agent.tenant_id != context.tenant_id
    ):
        raise agent_not_found()
    return await read_policy(db, context, agent_id)


@router.put("/{agent_id}/team-policy")
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def update_team_policy(
    agent_id: uuid.UUID,
    body: TeamPolicy,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> TeamPolicyView:
    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_edit")
    _require_standard_profile(agent)
    result = await save_policy(db, context, agent_id, body)
    await db.commit()
    return result
