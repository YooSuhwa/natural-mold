from __future__ import annotations

import uuid
from functools import partial

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import require_agent_run
from app.authz.conversation_scope import (
    can_read_conversation_run_id,
    load_private_conversation,
    lock_private_conversation,
)
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.policies import PRIVATE, RES, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.metadata import VisibleTitles
from app.conversation_gate.snapshot import protect_run_metadata
from app.dependencies import (
    CurrentUser,
    get_current_user,
    get_db,
    get_org_context,
    owned_conversation,
    verify_csrf,
)
from app.error_codes import agent_not_found, conversation_not_found
from app.models.conversation import SETTINGS_TEST_SOURCE, Conversation
from app.schemas.conversation import (
    ConversationAgentBrief,
    ConversationCreate,
    ConversationListEnvelope,
    ConversationResponse,
    ConversationSort,
    ConversationUpdate,
    ConversationWithAgentListEnvelope,
    ConversationWithAgentResponse,
    SettingsTestConversationCreate,
)
from app.schemas.conversation_run import ConversationRunResponse
from app.schemas.conversation_scope import ConversationMutation
from app.services import agent_access_views, chat_service, conversation_run_service
from app.services.ag_ui_read_target import conversation_output_policy
from app.services.agent_image_paths import build_agent_image_url
from app.services.chat.conversations import owned_agent_profile
from app.services.conversation_audit_service import record_conversation_audit
from app.services.retention.conversations import remove_conversation_files

router = APIRouter(tags=["conversations"])


async def _mutation_response(
    db: AsyncSession, row: Conversation, context: OrgContext
) -> ConversationResponse:
    # The mutation already committed. Omit its optional title if the reader's
    # current detector is unavailable, so clients can acknowledge the write once.
    response = ConversationResponse.model_validate(row)
    try:
        titles = await VisibleTitles.for_conversation(db, row, context)
        title = await titles.title(row.title)
        await titles.confirm(db, context)
    except GateRejected:
        title = None
    return response.model_copy(update={"title": title})


async def _conversation_with_agent_response(
    conversation: Conversation,
    titles: VisibleTitles,
    active_run: ConversationRunResponse | None = None,
) -> ConversationWithAgentResponse:
    agent = conversation.agent
    base = ConversationResponse.model_validate(conversation).model_dump()
    base["title"] = await titles.title(conversation.title)
    base["active_run"] = protect_run_metadata(active_run) if titles.policy else active_run
    return ConversationWithAgentResponse(
        **base,
        agent=None
        if agent is None
        else ConversationAgentBrief(
            id=agent.id,
            name=agent.name,
            image_url=build_agent_image_url(
                agent.id,
                updated_at=agent.updated_at,
                image_path=agent.image_path,
            ),
        ),
    )


async def _active_runs_by_conversation(
    db: AsyncSession,
    items: list[Conversation],
    context: OrgContext,
) -> dict[uuid.UUID, ConversationRunResponse]:
    active_runs = await conversation_run_service.active_runs_for_conversations(
        db,
        [item.id for item in items],
        context=context,
    )
    return {
        conversation_id: ConversationRunResponse.model_validate(run)
        for conversation_id, run in active_runs.items()
    }


async def _conversation_responses_with_active_runs(
    db: AsyncSession,
    items: list[Conversation],
    context: OrgContext,
    titles: VisibleTitles,
) -> list[ConversationResponse]:
    active_runs = await _active_runs_by_conversation(db, items, context)
    return [
        ConversationResponse.model_validate(item).model_copy(
            update={
                "title": await titles.title(item.title),
                "active_run": protect_run_metadata(active_runs.get(item.id))
                if titles.policy
                else active_runs.get(item.id),
            }
        )
        for item in items
    ]


@router.get(
    "/api/conversations/page",
    response_model=ConversationWithAgentListEnvelope,
)
@authz_policy(PRIVATE("conversations"))
async def list_global_conversations_page(
    response: Response,
    limit: int = Query(30, ge=1, le=100),
    cursor: str | None = Query(None),
    q: str | None = Query(None, max_length=100),
    sort: ConversationSort = Query("updated"),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    response.headers["Cache-Control"] = "private, no-store"
    titles = await VisibleTitles.for_list(db, context)
    try:
        items, next_cursor, has_more = await titles.page(
            partial(chat_service.list_global_conversations_page, db, context),
            scope="global",
            limit=limit,
            cursor=cursor,
            q=q,
            sort=sort,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid cursor") from exc
    active_runs = await _active_runs_by_conversation(db, items, context)
    result = ConversationWithAgentListEnvelope(
        items=[
            await _conversation_with_agent_response(
                item, titles, active_run=active_runs.get(item.id)
            )
            for item in items
        ],
        next_cursor=next_cursor,
        has_more=has_more,
    )

    await titles.confirm(db, context)
    return result


@router.get(
    "/api/conversations/{conversation_id}",
    response_model=ConversationWithAgentResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_conversation_detail(
    response: Response,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    response.headers["Cache-Control"] = "private, no-store"
    conv = await chat_service.get_owned_ui_conversation_with_agent(db, conversation_id, context)
    if not conv:
        raise conversation_not_found()
    active_runs = await _active_runs_by_conversation(db, [conv], context)
    active_run = active_runs.get(conv.id)
    if active_run is not None and not await can_read_conversation_run_id(
        db, conv, active_run.id, context
    ):
        active_run = None
    titles = await VisibleTitles.for_conversation(db, conv, context)
    result = await _conversation_with_agent_response(conv, titles, active_run=active_run)
    await titles.confirm(db, context)
    return result


@router.get(
    "/api/agents/{agent_id}/conversations/page",
    response_model=ConversationListEnvelope,
)
@authz_policy(PRIVATE("conversations"))
async def list_conversations_page(
    response: Response,
    agent_id: uuid.UUID,
    limit: int = Query(30, ge=1, le=100),
    cursor: str | None = Query(None),
    q: str | None = Query(None, max_length=100),
    sort: ConversationSort = Query("updated"),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    response.headers["Cache-Control"] = "private, no-store"
    profile = await owned_agent_profile(db, agent_id, context)
    if profile is None:
        raise agent_not_found()
    titles = await VisibleTitles.for_list(db, context, profile=profile)
    try:
        items, next_cursor, has_more = await titles.page(
            partial(chat_service.list_conversations_page, db, agent_id, context=context),
            scope="agent",
            limit=limit,
            cursor=cursor,
            q=q,
            sort=sort,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid cursor") from exc
    result = ConversationListEnvelope(
        items=await _conversation_responses_with_active_runs(db, items, context, titles),
        next_cursor=next_cursor,
        has_more=has_more,
    )

    await titles.confirm(db, context)
    return result


@router.get(
    "/api/agents/{agent_id}/conversations",
    response_model=list[ConversationResponse],
)
@authz_policy(PRIVATE("conversations"))
async def list_conversations(
    response: Response,
    agent_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    response.headers["Cache-Control"] = "private, no-store"
    agent = await chat_service.get_run_agent_with_tools(db, agent_id, context)
    if not agent:
        raise agent_not_found()
    items = await chat_service.list_conversations(db, agent_id, context)
    titles = await VisibleTitles.for_list(db, context, profile=agent.runtime_profile)
    responses = await _conversation_responses_with_active_runs(db, items, context, titles)
    await titles.confirm(db, context)
    return responses


@router.post(
    "/api/agents/{agent_id}/conversations",
    response_model=ConversationResponse,
    status_code=201,
)
@authz_policy(PRIVATE("conversations"))
async def create_conversation(
    agent_id: uuid.UUID,
    data: ConversationCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    agent = await chat_service.get_run_agent_with_tools(db, agent_id, context)
    if not agent:
        raise agent_not_found()
    await require_agent_run(context, agent_id, authz=authz)  # legacy gate above: in scope
    conv = await chat_service.create_conversation(db, agent_id, data.title, context=context)
    titles = VisibleTitles(await conversation_output_policy(db, conv, context))
    await record_conversation_audit(
        db,
        user=user,
        request=request,
        action="conversation.create",
        conversation_id=conv.id,
        agent_id=agent_id,
        title=None if titles.policy else conv.title,
    )
    await db.commit()
    return await _mutation_response(db, conv, context)


@router.post(
    "/api/agents/{agent_id}/conversations/settings-test",
    response_model=ConversationResponse,
    status_code=201,
)
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def create_settings_test_conversation(
    agent_id: uuid.UUID,
    data: SettingsTestConversationCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> Conversation:
    await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_edit")
    await require_agent_run(context, agent_id, authz=authz)
    conversation_id = uuid.uuid5(
        agent_id,
        f"{SETTINGS_TEST_SOURCE}:{context.tenant_id}:{context.org_id}:"
        f"{context.user_id}:{data.request_id}",
    )
    await acquire_execution_proof(db, context, root_agent_id=agent_id)
    existing = await load_private_conversation(db, conversation_id, context)
    if existing is not None:
        if existing.source != SETTINGS_TEST_SOURCE or existing.agent_id != agent_id:
            raise conversation_not_found()
        return existing
    conversation = await chat_service.create_conversation(
        db, agent_id, context=context, source=SETTINGS_TEST_SOURCE, conversation_id=conversation_id
    )
    await record_conversation_audit(
        db,
        user=user,
        request=request,
        action="conversation.settings_test_create",
        conversation_id=conversation_id,
        agent_id=agent_id,
    )
    await db.commit()
    return conversation


@router.post(
    "/api/agents/{agent_id}/conversations/draft",
    response_model=ConversationResponse,
    status_code=201,
)
@authz_policy(PRIVATE("conversations"))
async def create_draft_conversation(
    agent_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    agent = await chat_service.get_run_agent_with_tools(db, agent_id, context)
    if not agent:
        raise agent_not_found()
    await require_agent_run(context, agent_id, authz=authz)  # legacy gate above: in scope
    conv = await chat_service.create_conversation(db, agent_id, context=context, source="draft")
    await record_conversation_audit(
        db,
        user=user,
        request=request,
        action="conversation.draft_create",
        conversation_id=conv.id,
        agent_id=agent_id,
        title=conv.title,
    )
    await db.commit()
    return conv


@router.patch(
    "/api/conversations/{conversation_id}",
    response_model=ConversationResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def update_conversation(
    conversation_id: uuid.UUID,
    data: ConversationUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    conv: Conversation = Depends(owned_conversation),
    context: OrgContext = Depends(get_org_context),
):
    updated = await chat_service.update_conversation(
        db, ConversationMutation(conv.id, context, data)
    )
    titles = VisibleTitles(await conversation_output_policy(db, updated, context))
    await record_conversation_audit(
        db,
        user=user,
        request=request,
        action="conversation.update",
        conversation_id=updated.id,
        agent_id=updated.agent_id,
        title=None if titles.policy else updated.title,
        metadata={"changed_fields": sorted(data.model_fields_set)},
    )
    await db.commit()
    return await _mutation_response(db, updated, context)


@router.post(
    "/api/conversations/{conversation_id}/read",
    response_model=ConversationResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def mark_conversation_read(
    conversation_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    conv: Conversation = Depends(owned_conversation),
    context: OrgContext = Depends(get_org_context),
):
    updated = await chat_service.mark_conversation_read(db, conv.id, context)
    titles = VisibleTitles(await conversation_output_policy(db, updated, context))
    await record_conversation_audit(
        db,
        user=user,
        request=request,
        action="conversation.mark_read",
        conversation_id=updated.id,
        agent_id=updated.agent_id,
        title=None if titles.policy else updated.title,
    )
    await db.commit()
    return await _mutation_response(db, updated, context)


@router.delete("/api/conversations/{conversation_id}", status_code=204)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def delete_conversation(
    conversation_id: uuid.UUID,
    request: Request,
    only_if_draft: bool = False,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
):
    # Deleting one's retained data does not disclose a detached child's history.
    conv = await lock_private_conversation(db, conversation_id, context)
    if only_if_draft and conv.source != "draft":
        return
    titles = VisibleTitles(await conversation_output_policy(db, conv, context))
    await record_conversation_audit(
        db,
        user=user,
        request=request,
        action="conversation.delete",
        conversation_id=conv.id,
        agent_id=conv.agent_id,
        title=None if titles.policy else conv.title,
    )
    deleted = await chat_service.delete_conversation(db, conv, context)
    await db.commit()
    await remove_conversation_files(deleted)
