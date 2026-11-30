from __future__ import annotations

import json
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app import dependencies
from app.agent_runtime.memory_paths import allowed_scopes_for
from app.authz.memory_agent_access import agent_edit_context
from app.authz.org_context import OrgContext
from app.authz.org_control import OrgControlTarget, load_org_write_control
from app.authz.policies import PRIVATE, RES, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.error_codes import agent_not_found, memory_not_found, memory_proposal_not_found
from app.exceptions import ValidationError
from app.schemas.memory import (
    AgentMemorySettingsOut,
    AgentMemorySettingsUpdate,
    ApprovalAxes,
    MemoryActivityOut,
    MemoryBulkApprove,
    MemoryBulkApproveOut,
    MemoryBulkDelete,
    MemoryBulkSkip,
    MemoryDeletionReceipt,
    MemoryPolicyOut,
    MemoryProfileLineOut,
    MemoryProfileOut,
    MemoryProfilesOut,
    MemoryProfileUpdate,
    MemoryProposalApprovalOut,
    MemoryProposalCreate,
    MemoryProposalEditApprove,
    MemoryProposalOut,
    MemoryProposalSourceOut,
    MemoryRecallPreviewIn,
    MemoryRecallPreviewItem,
    MemoryRecallPreviewOut,
    MemoryRecordCreate,
    MemoryRecordOut,
    MemoryRecordUpdate,
    MemoryRevisionOut,
    MemoryRevoke,
    MemoryTenantPolicyOut,
    MemoryTenantPolicyValues,
    MemoryVectorModelOut,
    MemoryVectorStatusOut,
    MemoryVectorUpdate,
    UserMemorySettingsOut,
    UserMemorySettingsUpdate,
)
from app.services import (
    memory_consolidation,
    memory_lifecycle,
    memory_profile,
    memory_recall,
    memory_service,
    memory_tenant_policy,
    memory_vectors,
    memory_writes,
)
from app.services.memory_policy import effective_mode, mode_axes, tenant_kind, tenant_memory_policy
from app.tenancy.admin_context import TenantAdminTarget, load_tenant_admin_context

router = APIRouter(tags=["memory"])


@router.get("/api/me/memory-settings", response_model=UserMemorySettingsOut)
@authz_policy(PRIVATE("user_memory_settings"))
async def get_user_memory_settings(
    db: AsyncSession = Depends(dependencies.get_company_db),
    user: CurrentUser = Depends(get_current_user),
) -> UserMemorySettingsOut:
    settings = await memory_service.get_user_settings(db, user.id)
    return UserMemorySettingsOut.model_validate(settings)


@router.patch("/api/me/memory-settings", response_model=UserMemorySettingsOut)
@authz_policy(PRIVATE("user_memory_settings"))
async def update_user_memory_settings(
    payload: UserMemorySettingsUpdate,
    _csrf: None = Depends(verify_csrf),
    db: AsyncSession = Depends(dependencies.get_company_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> UserMemorySettingsOut:
    if payload.approval_mode is not None:
        tenant = tenant_memory_policy(
            await memory_writes.tenant_settings_for(db, context.tenant_id)
        )
        if payload.approval_mode not in tenant.allowed_modes:
            raise ValidationError("MEMORY_MODE_NOT_ALLOWED", "이 승인 모드는 쓸 수 없습니다")
    settings = await memory_service.update_user_settings(db, user.id, payload)
    return UserMemorySettingsOut.model_validate(settings)


@router.get("/api/me/memory-policy", response_model=MemoryPolicyOut)
@authz_policy(PRIVATE("user_memory_settings"))
async def get_memory_policy(
    db: AsyncSession = Depends(dependencies.get_company_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> MemoryPolicyOut:
    """Plan 15 (5.11, Q9): the mode in force and the tenant's allowed modes."""
    raw = await memory_writes.tenant_settings_for(db, context.tenant_id)
    tenant = tenant_memory_policy(raw)
    settings = await memory_service.get_user_settings(db, user.id)
    mode = effective_mode(
        memory_enabled=settings.memory_enabled,
        approval_mode=settings.approval_mode,
        legacy_write_policy=settings.memory_write_policy,
        tenant=tenant,
    )
    return MemoryPolicyOut(
        tenant_kind=tenant_kind(raw),
        effective_mode=mode,  # type: ignore[arg-type]
        axes=ApprovalAxes(**mode_axes(mode, settings.approval_axes)),
        allowed_modes=sorted(tenant.allowed_modes),  # type: ignore[arg-type]
        default_mode=tenant.default_mode,  # type: ignore[arg-type]
        consolidation_enabled=tenant.consolidation_enabled and settings.consolidation_enabled,
        tenant_consolidation_enabled=tenant.consolidation_enabled,
    )


@router.get("/api/agents/{agent_id}/memory-settings", response_model=AgentMemorySettingsOut)
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def get_agent_memory_settings(
    agent_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> AgentMemorySettingsOut:
    scope = await agent_edit_context(db, authz, context, agent_id)  # F-09: can_edit holders
    settings = await memory_service.get_agent_settings(db, agent_id, scope)
    if settings is None:
        raise agent_not_found()
    return await _agent_settings_out(db, settings, scope)


@router.patch(
    "/api/agents/{agent_id}/memory-settings",
    response_model=AgentMemorySettingsOut,
)
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def update_agent_memory_settings(
    agent_id: uuid.UUID,
    payload: AgentMemorySettingsUpdate,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> AgentMemorySettingsOut:
    owner = await agent_edit_context(db, authz, context, agent_id)  # F-09: editors too
    update = memory_service.update_agent_settings
    settings = await update(db, agent_id, owner, payload, actor=context)
    if settings is None:
        raise agent_not_found()
    return await _agent_settings_out(db, settings, owner)


async def _agent_settings_out(
    db: AsyncSession, settings: object, scope: OrgContext
) -> AgentMemorySettingsOut:
    from app.services.agent_memory_settings import company_records_ceiling

    out = AgentMemorySettingsOut.model_validate(settings)
    return out.model_copy(
        update={"company_records_ceiling": await company_records_ceiling(db, scope.tenant_id)}
    )


@router.get("/api/memories", response_model=list[MemoryRecordOut])
@authz_policy(PRIVATE("memory_records"))
async def list_memories(
    scope: Literal["all", "user", "agent"] = Query("all"),
    agent_id: uuid.UUID | None = None,
    q: str | None = None,
    status: Literal["active", "revoked", "review", "all"] = Query("active"),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> list[MemoryRecordOut]:
    records = await memory_service.list_memory_records(
        db,
        context=context,
        scope=None if scope == "all" else scope,
        agent_id=agent_id,
        q=q,
        status=status,
    )
    return [MemoryRecordOut.model_validate(record) for record in records]


@router.post("/api/memories", response_model=MemoryRecordOut, status_code=201)
@authz_policy(PRIVATE("memory_records"))
async def create_memory(
    payload: MemoryRecordCreate,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryRecordOut:
    # A person typed it on the memory screens: ``user_stated`` (plan 15, 5.3-1), still checked.
    result = await memory_writes.write_memory(
        db,
        context=context,
        write=memory_writes.MemoryWrite(
            scope=payload.scope,
            content=payload.content,
            reason=payload.reason,
            agent_id=payload.agent_id,
            conversation_id=payload.source_conversation_id,
            source_run_id=payload.source_run_id,
        ),
    )
    if result.record is None:
        raise agent_not_found()
    return MemoryRecordOut.model_validate(result.record)


@router.patch("/api/memories/{memory_id}", response_model=MemoryRecordOut)
@authz_policy(PRIVATE("memory_records", param="memory_id"))
async def update_memory(
    memory_id: uuid.UUID,
    payload: MemoryRecordUpdate,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryRecordOut:
    record = await memory_service.update_memory_record(
        db,
        memory_id=memory_id,
        context=context,
        payload=payload,
    )
    if record is None:
        raise memory_not_found()
    return MemoryRecordOut.model_validate(record)


@router.delete("/api/memories/{memory_id}", status_code=204)
@authz_policy(PRIVATE("memory_records", param="memory_id"))
async def delete_memory(
    memory_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> Response:
    deleted = await memory_service.delete_memory_record(
        db,
        memory_id=memory_id,
        context=context,
    )
    if not deleted:
        raise memory_not_found()
    return Response(status_code=204)


@router.get("/api/memories/export")
@authz_policy(PRIVATE("memory_records"))
async def export_memories(
    format: Literal["json", "markdown"] = Query("json"),
    scope: Literal["all", "user", "agent"] = Query("all"),
    agent_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> Response:
    """Plan 15 (5.7): everything the person owns, as JSON or readable Markdown."""
    body = await memory_lifecycle.export(db, context=context, scope=scope, agent_id=agent_id)
    if format == "markdown":
        return PlainTextResponse(
            memory_lifecycle.export_markdown(body),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="memories.md"'},
        )
    return Response(
        content=json.dumps(body, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="memories.json"'},
    )


@router.get("/api/me/memory-activity", response_model=list[MemoryActivityOut])
@authz_policy(PRIVATE("memory_records"))
async def list_memory_activity(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> list[MemoryActivityOut]:
    rows = await memory_lifecycle.activity(db, context=context)
    return [
        MemoryActivityOut(
            id=row.id,
            action=row.action,
            target_type=row.target_type,
            target_id=row.target_id,
            created_at=row.created_at,
            metadata=dict(row.event_metadata or {}),
        )
        for row in rows
    ]


@router.get("/api/memories/delete-scope/count")
@authz_policy(PRIVATE("memory_records"))
async def count_memories_in_scope(
    scope: Literal["all", "user", "agent"] = Query("all"),
    agent_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> dict[str, int]:
    count = await memory_lifecycle.count_scope(db, context=context, scope=scope, agent_id=agent_id)
    return {"count": count}


@router.post("/api/memories/delete-scope", response_model=MemoryDeletionReceipt)
@authz_policy(PRIVATE("memory_records"))
async def delete_memories_in_scope(
    payload: MemoryBulkDelete,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryDeletionReceipt:
    return await memory_lifecycle.delete_scope(
        db,
        context=context,
        scope=payload.scope,
        agent_id=payload.agent_id,
        confirm_count=payload.confirm_count,
    )


@router.post("/api/memories/{memory_id}/revoke", response_model=MemoryRecordOut)
@authz_policy(PRIVATE("memory_records", param="memory_id"))
async def revoke_memory(
    memory_id: uuid.UUID,
    payload: MemoryRevoke,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryRecordOut:
    record = await memory_lifecycle.revoke(
        db, context=context, memory_id=memory_id, reason=payload.reason
    )
    if record is None:
        raise memory_not_found()
    return MemoryRecordOut.model_validate(record)


@router.post("/api/memories/{memory_id}/restore", response_model=MemoryRecordOut)
@authz_policy(PRIVATE("memory_records", param="memory_id"))
async def restore_memory(
    memory_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryRecordOut:
    record = await memory_lifecycle.restore(db, context=context, memory_id=memory_id)
    if record is None:
        raise memory_not_found()
    return MemoryRecordOut.model_validate(record)


@router.get("/api/memories/{memory_id}/revisions", response_model=list[MemoryRevisionOut])
@authz_policy(PRIVATE("memory_records", param="memory_id"))
async def list_memory_revisions(
    memory_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> list[MemoryRevisionOut]:
    rows = await memory_lifecycle.list_revisions(db, context=context, memory_id=memory_id)
    if rows is None:
        raise memory_not_found()
    return [MemoryRevisionOut.model_validate(row) for row in rows]


@router.get("/api/memory-proposals", response_model=list[MemoryProposalOut])
@authz_policy(PRIVATE("memory_proposals"))
async def list_memory_proposals(
    status: Literal["pending", "approved", "rejected", "all"] = Query("pending"),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> list[MemoryProposalOut]:
    proposals = await memory_service.list_memory_proposals(db, context=context, status=status)
    return await _proposals_out(db, context, proposals)


async def _proposals_out(
    db: AsyncSession, context: OrgContext, proposals: list[Any]
) -> list[MemoryProposalOut]:
    """Proposals with the memories they change and whether they may be approved in bulk."""
    sources = await memory_consolidation.proposal_sources(db, context, proposals)
    out = []
    for proposal in proposals:
        view = MemoryProposalOut.model_validate(proposal)
        view.sources = [
            MemoryProposalSourceOut(
                id=s.id,
                content=s.content,
                status=s.status,
                kind=s.kind,
                provenance=s.provenance,
            )
            for s in sources.get(proposal.id, [])
        ]
        view.bulk_block = memory_consolidation.bulk_eligible(proposal)
        out.append(view)
    return out


@router.post("/api/memory-proposals/bulk-approve", response_model=MemoryBulkApproveOut)
@authz_policy(PRIVATE("memory_proposals"))
async def bulk_approve_memory_proposals(
    payload: MemoryBulkApprove,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryBulkApproveOut:
    """Approve the unmarked ones (5.6): a marked, contradicting or person-replacing
    proposal is skipped with its reason and waits for a decision of its own."""
    approved: list[uuid.UUID] = []
    skipped: list[MemoryBulkSkip] = []
    for proposal_id in dict.fromkeys(payload.ids):
        proposal = await memory_service.get_memory_proposal(
            db, proposal_id=proposal_id, context=context
        )
        if proposal is None:
            skipped.append(MemoryBulkSkip(id=proposal_id, reason="not_found"))
            continue
        blocked = memory_consolidation.bulk_eligible(proposal)
        if blocked is not None:
            skipped.append(MemoryBulkSkip(id=proposal_id, reason=blocked))
            continue
        try:
            done = await memory_service.approve_memory_proposal(
                db, proposal_id=proposal_id, context=context
            )
        except ValidationError as exc:
            skipped.append(MemoryBulkSkip(id=proposal_id, reason=exc.code.lower()))
            continue
        if done is None:
            skipped.append(MemoryBulkSkip(id=proposal_id, reason="not_pending"))
        else:
            approved.append(proposal_id)
    return MemoryBulkApproveOut(approved=approved, skipped=skipped)


@router.post("/api/memory-proposals", response_model=MemoryProposalOut, status_code=201)
@authz_policy(PRIVATE("memory_proposals"))
async def create_memory_proposal(
    payload: MemoryProposalCreate,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryProposalOut:
    proposal = await memory_service.create_memory_proposal(
        db,
        context=context,
        payload=payload,
    )
    if proposal is None:
        raise agent_not_found()
    return MemoryProposalOut.model_validate(proposal)


@router.get("/api/memory-proposals/{proposal_id}", response_model=MemoryProposalOut)
@authz_policy(PRIVATE("memory_proposals", param="proposal_id"))
async def get_memory_proposal(
    proposal_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> MemoryProposalOut:
    proposal = await memory_service.get_memory_proposal(
        db,
        proposal_id=proposal_id,
        context=context,
    )
    if proposal is None:
        raise memory_proposal_not_found()
    return MemoryProposalOut.model_validate(proposal)


@router.post(
    "/api/memory-proposals/{proposal_id}/approve",
    response_model=MemoryProposalApprovalOut,
)
@authz_policy(PRIVATE("memory_proposals", param="proposal_id"))
async def approve_memory_proposal(
    proposal_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryProposalApprovalOut:
    approved = await memory_service.approve_memory_proposal(
        db,
        proposal_id=proposal_id,
        context=context,
    )
    if approved is None:
        raise memory_proposal_not_found()
    proposal, memory = approved
    return MemoryProposalApprovalOut(
        proposal=MemoryProposalOut.model_validate(proposal),
        memory=MemoryRecordOut.model_validate(memory) if memory is not None else None,
    )


@router.post(
    "/api/memory-proposals/{proposal_id}/edit-and-approve",
    response_model=MemoryProposalApprovalOut,
)
@authz_policy(PRIVATE("memory_proposals", param="proposal_id"))
async def edit_and_approve_memory_proposal(
    proposal_id: uuid.UUID,
    payload: MemoryProposalEditApprove,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryProposalApprovalOut:
    approved = await memory_service.approve_memory_proposal(
        db,
        proposal_id=proposal_id,
        context=context,
        content=payload.content,
        reason=payload.reason,
    )
    if approved is None:
        raise memory_proposal_not_found()
    proposal, memory = approved
    return MemoryProposalApprovalOut(
        proposal=MemoryProposalOut.model_validate(proposal),
        memory=MemoryRecordOut.model_validate(memory) if memory is not None else None,
    )


@router.post("/api/memory-proposals/{proposal_id}/reject", response_model=MemoryProposalOut)
@authz_policy(PRIVATE("memory_proposals", param="proposal_id"))
async def reject_memory_proposal(
    proposal_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryProposalOut:
    proposal = await memory_service.reject_memory_proposal(
        db,
        proposal_id=proposal_id,
        context=context,
    )
    if proposal is None:
        raise memory_proposal_not_found()
    return MemoryProposalOut.model_validate(proposal)


# Plan 15 (PR-B2, 5.12): "내 프로필" and "작업 메모"; 5.9: the recall preview.


def _profile_out(view: memory_profile.ProfileView) -> MemoryProfileOut:
    return MemoryProfileOut(
        kind=view.kind,
        agent_id=view.agent_id,
        trigger_id=view.trigger_id,
        lines=[
            MemoryProfileLineOut(
                id=line.id,
                text=line.text,
                origin=line.origin
                if line.origin in ("user", "pinned", "consolidation", "schedule")
                else "user",
                sources=list(line.sources),
                readable=line.id in view.readable,
                section=_section_out(line.section) if view.kind == "trigger_memo" else None,
            )
            for line in view.lines
        ],
        tokens=view.tokens,
        budget_tokens=view.budget,
        version=view.version,
    )


def _section_out(value: str | None) -> Literal["recent", "basics", "tips"]:
    return value if value in ("recent", "tips") else "basics"  # type: ignore[return-value]


@router.get("/api/me/memory-profile", response_model=MemoryProfilesOut)
@authz_policy(PRIVATE("memory_profile_docs"))
async def get_memory_profile(
    agent_id: uuid.UUID | None = Query(default=None),
    trigger_id: uuid.UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> MemoryProfilesOut:
    user_view = await memory_profile.view(db, context, "user_profile", None)
    work = trigger = None
    if agent_id is not None:
        await memory_profile.agent_for(db, context, "work_memo", agent_id)
        work = _profile_out(await memory_profile.view(db, context, "work_memo", agent_id))
    if trigger_id is not None:
        owner = await memory_profile.trigger_agent(db, context, trigger_id)
        trigger = _profile_out(
            await memory_profile.view(db, context, "trigger_memo", owner, trigger_id)
        )
    return MemoryProfilesOut(
        user_profile=_profile_out(user_view), work_memo=work, trigger_memo=trigger
    )


@router.put("/api/me/memory-profile/{kind}", response_model=MemoryProfileOut)
@authz_policy(PRIVATE("memory_profile_docs"))
async def update_memory_profile(
    kind: Literal["user_profile", "work_memo", "trigger_memo"],
    payload: MemoryProfileUpdate,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryProfileOut:
    view = await memory_profile.replace_lines(
        db,
        context,
        kind=kind,
        agent_id=payload.agent_id,
        texts=[(line.id, line.text, line.section) for line in payload.lines],
        expected_version=payload.version,
        trigger_id=payload.trigger_id,
    )
    return _profile_out(view)


@router.post("/api/memories/{memory_id}/pin", response_model=MemoryProfileOut)
@authz_policy(PRIVATE("memory_records", param="memory_id"))
async def pin_memory(
    memory_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryProfileOut:
    view = await memory_profile.pin(db, context, memory_id=memory_id)
    if view is None:
        raise memory_not_found()
    return _profile_out(view)


@router.delete("/api/memories/{memory_id}/pin", response_model=MemoryProfileOut)
@authz_policy(PRIVATE("memory_records", param="memory_id"))
async def unpin_memory(
    memory_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryProfileOut:
    view = await memory_profile.unpin(db, context, memory_id=memory_id)
    if view is None:
        raise memory_not_found()
    return _profile_out(view)


@router.post("/api/me/memory-recall-preview", response_model=MemoryRecallPreviewOut)
@authz_policy(PRIVATE("memory_records"))
async def preview_memory_recall(
    payload: MemoryRecallPreviewIn,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryRecallPreviewOut:
    """What a chat run would recall for ``message`` now (nothing is recorded)."""
    if payload.agent_id is not None:
        await memory_profile.agent_for(db, context, "work_memo", payload.agent_id)
    policy = await memory_service.resolve_effective_policy(
        db, context=context, agent_id=payload.agent_id
    )
    scopes = allowed_scopes_for("chat", policy.allowed_scopes) if policy.read_enabled else None
    budget = memory_recall.AUTO_BUDGET_TOKENS
    if scopes is None:
        return MemoryRecallPreviewOut(
            mode="skipped", analyzer="", vector="off", budget_tokens=budget
        )
    profile = await memory_profile.for_run(
        db,
        context,
        agent_id=payload.agent_id,
        user_scope=scopes in ("user", "both"),
        agent_scope=scopes in ("agent", "both"),
    )
    result = await memory_recall.preview(
        db,
        context,
        messages=[payload.message, *payload.previous],
        filters=memory_recall.Filters(
            scopes=scopes, agent_id=payload.agent_id, exclude=profile.source_ids
        ),
    )
    return MemoryRecallPreviewOut(
        mode=result.mode,
        analyzer=result.analyzer,
        vector=result.vector,
        profile_lines=[line.text for _, line in profile.lines],
        items=[
            MemoryRecallPreviewItem(
                id=item.scored.record.id,
                scope=item.scored.record.scope,
                kind=item.scored.record.kind,
                content=item.scored.record.content[: memory_recall.AUTO_ITEM_CHARS],
                keyword=round(item.scored.keyword, 4),
                cosine=None if item.scored.cosine is None else round(item.scored.cosine, 4),
                search=round(item.scored.search, 4),
                final=round(item.scored.final, 4),
                included=item.included,
                left_out=item.left_out,
            )
            for item in result.items
        ],
        tokens=result.tokens,
        budget_tokens=budget,
    )


# Plan 15 Q14: the company memory vector model (company admins; a personal tenant's owner).


def _vector_model(model: memory_vectors.VectorModel) -> MemoryVectorModelOut:
    return MemoryVectorModelOut(
        id=model.id,
        display_name=model.display_name,
        model_name=model.model_name,
        provider=model.provider,
        dimensions=model.dimensions,
        source="company" if model.source == "company" else "platform",
    )


def _vector_out(result: memory_vectors.VectorStatus, *, can_manage: bool) -> MemoryVectorStatusOut:
    return MemoryVectorStatusOut(
        model=_vector_model(result.model) if result.model is not None else None,
        candidates=[_vector_model(row) for row in result.candidates],
        total=result.total,
        embedded=result.embedded,
        other_vectors=result.other_vectors,
        job_state=result.job_state,
        job_progress=result.job_progress,
        floor_measured=result.floor_measured,
        recall_mode=result.recall_mode,
        quality_floor=result.quality_floor,
        can_manage=can_manage,
    )


@router.get("/api/me/memory-vector", response_model=MemoryVectorStatusOut)
@authz_policy(PRIVATE("memory_records"))
async def get_memory_vector(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> MemoryVectorStatusOut:
    admin = await load_tenant_admin_context(db, user, TenantAdminTarget(context.tenant_id))
    result = await memory_vectors.status(db, admin.tenant, org_id=context.org_id)
    return _vector_out(result, can_manage="can_manage_tenant" in admin.permissions)


@router.put("/api/me/memory-vector", response_model=MemoryVectorStatusOut)
@authz_policy(PRIVATE("memory_records"))
async def put_memory_vector(
    payload: MemoryVectorUpdate,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryVectorStatusOut:
    if payload.expected_org_id is not None and payload.expected_org_id != context.org_id:
        raise ValidationError("MEMORY_ORGANIZATION_CHANGED", "현재 조직을 다시 확인해 주세요")
    recall_only = payload.recall_mode is not None and not payload.drop_vectors
    if recall_only:
        # The service checks that model_id still matches the locked company choice.
        await load_org_write_control(
            db, user, OrgControlTarget(context.org_id, "can_manage_policy"), context.tenant_id
        )
    admin = await load_tenant_admin_context(
        db, user, TenantAdminTarget(context.tenant_id, None if recall_only else "can_manage_tenant")
    )
    result = await memory_vectors.change(
        db,
        admin.tenant,
        context,
        model_id=payload.model_id,
        confirm_count=payload.confirm_count,
        drop_vectors=payload.drop_vectors,
        recall_mode=payload.recall_mode,
    )
    return _vector_out(result, can_manage="can_manage_tenant" in admin.permissions)


# Plan 15 (Q9, 5.11, 5.6): the company memory policy (company admins; a personal owner).


def _tenant_policy_out(tenant: Any, *, can_manage: bool) -> MemoryTenantPolicyOut:
    return MemoryTenantPolicyOut(
        tenant_kind=tenant_kind(tenant.settings),
        values=MemoryTenantPolicyValues(**memory_tenant_policy.values(tenant.settings)),
        defaults=MemoryTenantPolicyValues(**memory_tenant_policy.defaults(tenant.settings)),
        can_manage=can_manage,
    )


@router.get("/api/me/memory-tenant-policy", response_model=MemoryTenantPolicyOut)
@authz_policy(PRIVATE("memory_records"))
async def get_memory_tenant_policy(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> MemoryTenantPolicyOut:
    admin = await load_tenant_admin_context(db, user, TenantAdminTarget(context.tenant_id))
    return _tenant_policy_out(admin.tenant, can_manage="can_manage_tenant" in admin.permissions)


@router.put("/api/me/memory-tenant-policy", response_model=MemoryTenantPolicyOut)
@authz_policy(PRIVATE("memory_records"))
async def put_memory_tenant_policy(
    payload: MemoryTenantPolicyValues,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MemoryTenantPolicyOut:
    admin = await load_tenant_admin_context(
        db, user, TenantAdminTarget(context.tenant_id, permission="can_manage_tenant")
    )
    await memory_tenant_policy.update(db, admin.tenant, context, payload.model_dump())
    return _tenant_policy_out(admin.tenant, can_manage=True)
