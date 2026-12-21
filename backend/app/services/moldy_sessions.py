"""Allocate the managed profile and a hidden draft in one owner transaction."""

import shutil
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.moldy_access import require_action
from app.authz import registration
from app.authz.agent_delegations import commit_and_apply
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import require_execution_prefix
from app.authz.organization_execution_prefix import mark_org_writer
from app.authz.private_actor import require_private_actor
from app.authz.resource_gate import gate_list
from app.authz.resource_lifecycle import on_resource_created
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.config import settings
from app.error_codes import conversation_not_found, model_not_found
from app.exceptions import ConflictError
from app.feature_settings import MOLDY_MAIN, effective_setting
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.moldy import MoldyContext, MoldyProfile, MoldyRequest
from app.schemas.moldy import Address, Capabilities, Home, ModelChoice, SessionRequest
from app.schemas.moldy import Session as MoldySession
from app.services import moldy_access_state, moldy_bundle, moldy_models
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.chat.chat_execution_preparation import create_conversation
from app.services.model_service import list_models
from app.services.moldy_context import invalid_context, stale_context


def owner(context: OrgContext) -> dict[str, UUID]:
    return {"org_id": context.org_id, "tenant_id": context.tenant_id, "user_id": context.user_id}


async def _models(db: AsyncSession, ctx: OrgContext, authz: AuthzService) -> list[ModelChoice]:
    rows = await list_models(db, context=ctx)
    allowed = await gate_list(authz, ctx, "llm_model", "can_use", rows, lambda row: row["id"])
    return [
        ModelChoice.model_validate(row)
        for row in allowed
        if (not row["input_modalities"] or "text" in row["input_modalities"])
        and (not row["output_modalities"] or "text" in row["output_modalities"])
    ]


async def profile_for(
    db: AsyncSession, ctx: OrgContext, *, lock: bool = False
) -> MoldyProfile | None:
    query = (
        select(MoldyProfile)
        .where(private_scope_predicate(MoldyProfile, ctx))
        .execution_options(populate_existing=True)
    )
    return await db.scalar(query.with_for_update() if lock else query)


async def _agent_model(db: AsyncSession, ctx: OrgContext, profile: MoldyProfile) -> UUID:
    result = await db.scalar(
        select(Agent.model_id).where(
            private_scope_predicate(Agent, ctx),
            Agent.id == profile.agent_id,
            Agent.is_moldy_managed.is_(True),
            Agent.archived_at.is_(None),
            Agent.status == "active",
            Agent.runtime_profile == "standard",
            Agent.identity_mode == "fixed",
        )
    )
    if result is None or profile.provision_state != "ready":
        raise conversation_not_found()
    return result


async def address_for(db: AsyncSession, ctx: OrgContext, profile: MoldyProfile) -> Address:
    if profile.main_conversation_id is None:
        return Address(main_generation=profile.main_generation)
    row = (
        await db.execute(
            select(MoldyContext, Conversation.active_branch_checkpoint_id, Conversation.source)
            .join(Conversation, Conversation.id == MoldyContext.execution_conversation_id)
            .where(
                private_scope_predicate(MoldyContext, ctx),
                private_scope_predicate(Conversation, ctx),
                MoldyContext.profile_id == profile.id,
                MoldyContext.active.is_(True),
                MoldyContext.purpose == "main",
                MoldyContext.main_conversation_id == profile.main_conversation_id,
                MoldyContext.main_generation == profile.main_generation,
                Conversation.agent_id == profile.agent_id,
                Conversation.source.in_(("ui", "draft")),
                Conversation.agent_lifecycle_state == "active",
            )
        )
    ).one_or_none()
    if row is None:
        raise conversation_not_found()
    from app.feature_settings import CHAT_STEER
    from app.services.moldy_work_updates import enabled

    target, checkpoint, source = row
    caps = Capabilities()
    if (
        source == "ui"
        and settings.conversation_gate_web_enabled
        and (await effective_setting(db, MOLDY_MAIN, ctx)).value is True
    ):
        caps.protected_text_actions.extend(["queue_edit", "promote"])
        if (
            settings.chat_steer_enabled
            and (await effective_setting(db, CHAT_STEER, ctx)).value is True
        ):
            caps.protected_text_actions.extend(["steer", "apply"])
            if await enabled(db, ctx):
                caps.protected_text_actions.append("work_update")
    return Address(
        capabilities=caps,
        main_conversation_id=profile.main_conversation_id,
        main_generation=profile.main_generation,
        execution_conversation_id=target.execution_conversation_id,
        context_revision=target.context_revision,
        checkpoint_id=checkpoint,
    )


async def home(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, login_id: UUID | None = None
) -> Home:
    await require_private_actor(db, ctx)
    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        return Home(status="restricted")
    profile = await profile_for(db, ctx)
    models = await _models(db, ctx, authz)
    if profile is None:
        return Home(
            status="ready" if models else "setup_required",
            models=models,
            capabilities=Capabilities(access_v1=settings.moldy_access_ui_enabled),
            access=moldy_access_state.initial_access(),
        )
    current = await _agent_model(db, ctx, profile)
    await require_agent_run(ctx, profile.agent_id, authz=authz)
    address = await address_for(db, ctx, profile)
    selected = [model for model in models if model.id == current]
    suggested = None
    skill_pair = None
    instruction_ref = None
    delegation_ref = None
    builder_ref = None
    builder = None
    if selected and address.execution_conversation_id and address.checkpoint_id is None:
        from app.authz.moldy_tasks import eligible
        from app.services.chat.run_agents import get_run_agent_with_tools
        from app.services.moldy_tasks import latest_instruction

        agent = await get_run_agent_with_tools(db, profile.agent_id, ctx)
        from app.services.moldy_builder import builder_home

        latest = await latest_instruction(db, ctx, address.execution_conversation_id)
        from app.services.independent_jobs import independent_jobs_available, jobs_allowed

        if (
            latest
            and independent_jobs_available()
            and await jobs_allowed(db, ctx, user_started=True)
        ):
            delegation_ref = latest
        if latest:
            from app.schemas.moldy import MainContext
            from app.services.moldy_links import latest_pair
            from app.services.moldy_proposals import current as current_proposal

            skill_pair = await latest_pair(
                db, ctx, authz, address.execution_conversation_id, latest
            )
            suggested = await current_proposal(
                db,
                ctx,
                address.execution_conversation_id,
                MainContext.model_validate(address, from_attributes=True),
                latest,
            )
        builder_ref, builder = await builder_home(db, ctx, authz, profile, latest)
        if agent and await eligible(db, ctx, agent):
            instruction_ref = latest
    from app.services.moldy_handover import required
    from app.services.moldy_results import unread_count

    selectable = bool(address.execution_conversation_id and len(models) > len(selected))
    agent_row = (
        await db.get_one(Agent, profile.agent_id, populate_existing=True) if selectable else None
    )
    address.capabilities.access_v1 = settings.moldy_access_ui_enabled
    access = moldy_access_state.initial_access()
    if address.execution_conversation_id:
        access = (
            await moldy_access_state.snapshot(
                db,
                ctx,
                profile,
                address,
                login_id,
                check_busy=True,
                model_available=bool(selected),
            )
        ).view
    return Home(
        access=access,
        proposal=suggested,
        skill_pair=skill_pair,
        model_options=models if selectable else [],
        model_selection=moldy_models.selection(agent_row) if agent_row else None,
        handover_required=bool(
            selected
            and address.execution_conversation_id
            and await required(db, ctx, address.execution_conversation_id)
        ),
        **address.model_dump(),
        unread_work_count=await unread_count(
            db, ctx, address.main_conversation_id, address.main_generation
        ),
        agent_id=profile.agent_id,
        models=selected,
        document_skills=await moldy_bundle.document_skills(db, ctx, profile, authz)
        if selected
        else [],
        can_start_self_task=instruction_ref is not None,
        instruction_ref=instruction_ref,
        builder_instruction_ref=builder_ref,
        delegation_instruction_ref=delegation_ref,
        builder=builder,
        status="ready" if selected else "setup_required",
    )


async def allocate_profile(db: AsyncSession, ctx: OrgContext, authz: AuthzService, model_id: UUID):
    agent = Agent(
        **owner(ctx),
        name="몰디",
        is_moldy_managed=True,
        identity_mode="fixed",
        runtime_profile="standard",
        runtime_policy={"version": 1},
        model_id=model_id,
        system_prompt=(
            "사용자의 질문에 답하고 요청한 업무를 도와주세요. "
            "확인되지 않은 작업을 완료했다고 말하지 마세요."
        ),
    )
    await registration.admit_moldy_profile(db, ctx, agent)
    db.add(agent)
    await db.flush()
    change = await on_resource_created(db, agent, mode=authz.mode)
    profile = MoldyProfile(**owner(ctx), agent_id=agent.id)
    db.add(profile)
    await db.flush()
    return profile, change


async def start_session(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    data: SessionRequest,
    login_id: UUID | None = None,
) -> MoldySession:
    main = data.mode == "main"
    if main != (data.expected_generation is not None):
        raise invalid_context()
    if data.initial_access is not None and (not main or data.intent not in ("send", "upload")):
        raise invalid_context()
    switching = data.intent == "select_model"
    if switching:
        if not (main and data.previous and data.model_id and data.expected_selection):
            raise invalid_context()
    elif (
        data.expected_selection
        or (data.intent == "continue") != (data.previous is not None)
        or (data.previous and (not main or data.model_id))
    ):
        raise invalid_context()
    digest = ag_ui_request_digest(
        data.model_dump(mode="json", exclude={"previous"} if not data.previous else set())
    )
    await require_private_actor(db, ctx)
    prior = await profile_for(db, ctx)
    preparing = data.intent == "prepare_documents"
    if preparing or prior is None or not moldy_bundle.complete(prior):
        mark_org_writer(db)
    if data.previous:
        from app.authz.organization_execution_gateway import acquire_execution_proof

        if not prior or prior.main_conversation_id != data.previous.main.main_conversation_id:
            raise conversation_not_found()
        await acquire_execution_proof(db, ctx, root_agent_id=prior.agent_id)
    else:
        await require_execution_prefix(db, ctx)
    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        raise conversation_not_found()
    profile = await profile_for(db, ctx, lock=True)
    if data.previous and (
        not profile or profile.main_conversation_id != data.previous.main.main_conversation_id
    ):
        raise conversation_not_found()
    if data.previous:
        from app.authz.organization_execution_gateway import acquire_execution_proof

        await acquire_execution_proof(db, ctx, conversation_ids=(data.previous.conversation_id,))
    if data.intent == "prepare_documents" and (
        not main or not profile or not profile.main_conversation_id or data.model_id is not None
    ):
        raise invalid_context()
    generation = profile.main_generation if profile else 0
    if main and data.expected_generation != generation:
        raise stale_context()
    receipt = await db.scalar(
        select(MoldyRequest).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.request_id == data.request_id,
            MoldyRequest.operation == "session",
        )
    )
    if receipt and receipt.request_hash != digest:
        raise ConflictError("MOLDY_REQUEST_CONFLICT", "같은 요청으로 다른 대화를 열 수 없어요.")
    models = await _models(db, ctx, authz)
    if not models:
        raise ConflictError("MOLDY_MODEL_REQUIRED", "사용할 수 있는 대화 모델을 설정해 주세요.")
    model_id = data.model_id or (await _agent_model(db, ctx, profile) if profile else models[0].id)
    if not any(model.id == model_id for model in models):
        raise model_not_found()
    changes = []
    if profile is None:
        if receipt:
            raise conversation_not_found()
        profile, change = await allocate_profile(db, ctx, authz, model_id)
        changes.append(change)
    else:
        current = await _agent_model(db, ctx, profile)
        await require_agent_run(ctx, profile.agent_id, authz=authz)
        if switching and not receipt and data.previous and data.expected_selection:
            await moldy_models.choose(
                db, ctx, profile, data.previous, model_id, data.expected_selection
            )
        elif model_id != current:
            raise stale_context()
    first_main = main and profile.main_conversation_id is None
    cid = receipt.target_id if receipt else profile.main_conversation_id if main else None
    if cid is None:
        conv = await create_conversation(db, profile.agent_id, context=ctx, source="draft")
        cid = conv.id
        if main:
            profile.main_conversation_id = cid
            profile.revision += 1
            db.add(
                MoldyContext(
                    **owner(ctx),
                    profile_id=profile.id,
                    main_generation=generation,
                    context_revision=1,
                    main_conversation_id=cid,
                    execution_conversation_id=cid,
                )
            )
            await db.flush()
    elif not data.previous:
        if main and cid != profile.main_conversation_id:
            raise conversation_not_found()
        existing = await db.scalar(
            select(Conversation)
            .where(
                private_scope_predicate(Conversation, ctx),
                Conversation.id == cid,
                Conversation.agent_id == profile.agent_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if existing is None:
            raise conversation_not_found()
        if not receipt and existing.source == "draft":
            existing.last_activity_at = datetime.now(UTC)
    access_pref = None
    if main:
        access_pref = await moldy_access_state.preference(
            db,
            ctx,
            profile,
            create=True,
            lock=True,
            initial=data.initial_access if first_main and data.initial_access else "standard",
        )
        if not access_pref:
            raise stale_context()
        if data.initial_access and access_pref.preferred != data.initial_access:
            raise moldy_access_state.changed()
        if data.intent in ("upload", "prepare_documents") and access_pref.preferred == "read_only":
            require_action("read_only", data.intent)
    successor = None
    if switching and data.previous:
        successor = data.previous.conversation_id
    elif data.previous and not receipt:
        from app.services.moldy_handover import advance

        successor = await advance(db, ctx, profile, data.previous)
    if not receipt:
        db.add(
            MoldyRequest(
                **owner(ctx),
                operation="session",
                request_id=data.request_id,
                request_hash=digest,
                target_id=cid,
                execution_request_id=successor,
                main_generation=generation if main else None,
            )
        )
    address = await address_for(db, ctx, profile) if main else Address()
    if (
        data.previous
        and receipt
        and receipt.execution_request_id != address.execution_conversation_id
    ):
        raise stale_context()
    if data.initial_access and not first_main:
        current_access = await moldy_access_state.snapshot(db, ctx, profile, address, login_id)
        if current_access.view.effective != data.initial_access:
            raise moldy_access_state.changed()
    result = MoldySession(
        **address.model_dump(),
        agent_id=profile.agent_id,
        conversation_id=cid,
        profile_revision=profile.revision,
        url="/" if main else f"/agents/{profile.agent_id}/conversations/{cid}",
    )
    cleanup = []
    deferred = access_pref and (access_pref.preferred == "read_only" or access_pref.defer_bundle)
    if (
        not receipt
        and not data.previous
        and (preparing or (not deferred and not moldy_bundle.complete(profile)))
    ):
        installed, cleanup = await moldy_bundle.provision(
            db, ctx, profile, authz, refresh=preparing
        )
        changes.extend(installed)
        if access_pref and preparing:
            access_pref.defer_bundle = False
    if main:
        await db.flush()
        result.capabilities.access_v1 = settings.moldy_access_ui_enabled
        result.access_revision = (
            await moldy_access_state.snapshot(db, ctx, profile, address, login_id)
        ).view.revision
    await commit_and_apply(db, authz, *changes)
    for path in cleanup:
        shutil.rmtree(path, ignore_errors=True)
    return result
