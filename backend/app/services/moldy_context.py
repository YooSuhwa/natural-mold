"""Resolve server-owned main targets under the existing conversation execution lock."""

from uuid import UUID

from pydantic import ValidationError as SchemaError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import execution_scope, live_proof
from app.authz.scoping import private_scope_predicate, same_private_scope
from app.error_codes import conversation_not_found
from app.exceptions import ConflictError, ValidationError
from app.feature_settings import MOLDY_MAIN, effective_setting
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.moldy import MoldyContext, MoldyProfile
from app.schemas.moldy import MainContext


def stale_context() -> ConflictError:
    return ConflictError(
        "MOLDY_CONTEXT_CHANGED", "대화가 변경됐습니다. 새로고침 후 다시 확인해 주세요."
    )


def invalid_context() -> ValidationError:
    return ValidationError("MOLDY_CONTEXT_REQUIRED", "메인 대화를 다시 열어 주세요.")


async def _require_actor(db: AsyncSession, context: OrgContext) -> None:
    from app.authz.private_actor import require_private_actor
    from app.exceptions import AppError

    try:
        await require_private_actor(db, context)
    except AppError as error:
        raise conversation_not_found() from error


async def is_main_execution(db: AsyncSession, context: OrgContext, conversation_id: UUID) -> bool:
    return bool(
        await db.scalar(
            select(MoldyContext.id)
            .execution_options(autoflush=False)
            .where(
                private_scope_predicate(MoldyContext, context),
                MoldyContext.execution_conversation_id == conversation_id,
            )
        )
    )


async def resolve_main_target(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    main: MainContext | None,
    *,
    lock: bool = False,
    replay: bool = False,
) -> MoldyContext | None:
    """The caller acquires the execution proof before locking. Never redirect a stale write."""
    if lock:
        proof = live_proof(db)
        if (
            proof is None
            or proof.scope != execution_scope(context)
            or not proof.covers_conversation(conversation_id)
        ):
            raise conversation_not_found()
    else:
        await _require_actor(db, context)
    query = (
        select(MoldyContext, MoldyProfile, Conversation)
        .join(MoldyProfile, MoldyProfile.id == MoldyContext.profile_id)
        .join(Conversation, Conversation.id == MoldyContext.execution_conversation_id)
        .where(
            MoldyContext.execution_conversation_id == conversation_id,
            private_scope_predicate(MoldyContext, context),
            private_scope_predicate(MoldyProfile, context),
            private_scope_predicate(Conversation, context),
            Conversation.agent_id == MoldyProfile.agent_id,
            Conversation.source.in_(("ui", "draft")),
        )
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update(of=MoldyContext)
    row = (await db.execute(query)).one_or_none()
    if row is None:
        if main is not None or await is_main_execution(db, context, conversation_id):
            raise conversation_not_found()
        return None
    target, profile, conversation = row
    if target.purpose != "main" or profile.provision_state != "ready":
        raise conversation_not_found()
    if main is None:
        raise invalid_context()
    if main.main_conversation_id != target.main_conversation_id:
        raise conversation_not_found()
    if (
        profile.main_conversation_id != target.main_conversation_id
        or profile.main_generation != target.main_generation
        or main.main_generation != target.main_generation
    ):
        raise stale_context()
    if not replay:
        if not (await effective_setting(db, MOLDY_MAIN, context)).value:
            raise conversation_not_found()
        if (
            not target.active
            or main.context_revision != target.context_revision
            or main.checkpoint_id != conversation.active_branch_checkpoint_id
        ):
            raise stale_context()
    return target


async def require_ordinary_change(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, main: MainContext | None
) -> None:
    from app.exceptions import NotFoundError
    from app.services.conversation_run_queue_mutations import queue_input_not_found

    try:
        await _require_actor(db, context)
    except NotFoundError as exc:
        raise queue_input_not_found() from exc
    if main is not None or await is_main_execution(db, context, conversation_id):
        raise invalid_context()


async def validate_main_start(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    controls: object,
    *,
    replay: bool,
) -> MainContext | None:
    main = None
    if isinstance(controls, dict) and "main" in controls:
        try:
            main = MainContext.model_validate(controls["main"])
        except SchemaError:
            raise invalid_context() from None
    target = await resolve_main_target(db, context, conversation_id, main, lock=True, replay=replay)
    if target and not replay:
        from app.services.moldy_handover import required
        from app.services.moldy_models import check_model

        await check_model(db, context, target.profile_id)

        if await required(db, context, conversation_id):
            raise stale_context()
    return main


async def record_main_branch(
    db: AsyncSession, conversation: Conversation, checkpoint_id: str | None
) -> MainContext | None:
    """A -> B -> A must invalidate both old tabs, even if the checkpoint matches again."""
    from sqlalchemy import delete, update

    from app.models.moldy import MoldyDecision, MoldySearchItem, MoldySummary

    target = await db.scalar(
        select(MoldyContext)
        .where(
            MoldyContext.execution_conversation_id == conversation.id,
            same_private_scope(MoldyContext, conversation),
            MoldyContext.purpose == "main",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if target is None:
        return None
    if not target.active:
        raise stale_context()
    target.context_revision += 1
    target.checkpoint_id = checkpoint_id
    target.branch_id = checkpoint_id
    await db.execute(
        update(MoldySummary).where(MoldySummary.context_id == target.id).values(status="invalid")
    )
    await db.execute(
        update(MoldyDecision)
        .where(MoldyDecision.context_id == target.id, MoldyDecision.status == "current")
        .values(status="inactive")
    )
    await db.execute(delete(MoldySearchItem).where(MoldySearchItem.context_id == target.id))
    return MainContext.model_validate(target, from_attributes=True)


async def _retry_origin(
    db: AsyncSession, context: OrgContext, run: ConversationRun, marker: dict
) -> dict[str, list[str]]:
    """Bind a fresh web retry to the failed input within this main revision."""
    from app.agent_runtime.moldy_platform import NAME
    from app.authz.conversation_input_scope import input_bound_to_run
    from app.authz.conversation_run_scope import private_run_predicate
    from app.models.conversation_run_input import ConversationRunInput
    from app.services.ag_ui_queue_branch import bound_ag_ui_input
    from app.services.ag_ui_start_input import (
        OMITTED_MEDIA_SUFFIX,
        RETRY_REQUEST_PREFIX,
        retry_request_id,
    )

    metadata = run.metadata_json or {}
    request = metadata.get("client_request_id")
    current = metadata.get("queue_input_id")
    if (
        not isinstance(current, str)
        or not metadata.get("ag_ui_projection_version")
        or not isinstance(request, str)
        or not request.startswith(RETRY_REQUEST_PREFIX)
    ):
        return {}
    request = request.removesuffix(OMITTED_MEDIA_SUFFIX)
    try:
        submitted = UUID(current)
        previous = UUID(request.removeprefix(RETRY_REQUEST_PREFIX))
    except ValueError:
        return {}
    if request != retry_request_id(previous) or str(previous) == current:
        return {}
    cid = run.conversation_id
    original = (
        await db.execute(
            select(ConversationRun.id, ConversationRun.metadata_json)
            .join(ConversationRunInput, input_bound_to_run())
            .where(
                private_run_predicate(context),
                ConversationRun.conversation_id == cid,
                ConversationRun.agent_id == run.agent_id,
                ConversationRun.source == "chat",
                ConversationRun.status == "failed",
                ConversationRun.is_active.is_(False),
                ConversationRunInput.id == previous,
                ConversationRunInput.agent_id == run.agent_id,
                ConversationRunInput.source == "chat",
                ConversationRunInput.status.in_(("claimed", "failed")),
                bound_ag_ui_input(context, cid, previous),
                bound_ag_ui_input(context, cid, submitted),
            )
        )
    ).one_or_none()
    if (
        not original
        or (original.metadata_json or {}).get(NAME) != marker
        or (original.metadata_json or {}).get("queue_input_id") != str(previous)
    ):
        return {}
    return {"moldy_retry_origin": [str(previous), str(original.id)]}


async def _notice_access(db: AsyncSession, context: OrgContext) -> dict[str, dict]:
    """A result notice shows what the user's own runs show under the current access."""
    from app.services import moldy_access_run, moldy_access_state
    from app.services.moldy_sessions import profile_for

    profile = await profile_for(db, context)
    pref = await moldy_access_state.preference(db, context, profile) if profile else None
    bound = (
        moldy_access_run.Ceiling(
            preference=pref.id,
            epoch=pref.read_epoch,
            mode="read_only" if pref.preferred == "read_only" else "standard",
        )
        if pref
        else moldy_access_run.Ceiling()
    )
    return {moldy_access_run.KEY: bound.model_dump(mode="json")}


async def pin_unasked_run(db: AsyncSession, context: OrgContext, run_id: UUID) -> None:
    """Hold a run of the main chat that no question started to the access it goes on under.

    It is told of the main chat's tools like the runs before it. This is decided when the run
    starts, so one that was made before the update is held too.
    """
    from app.authz.conversation_run_scope import private_run_predicate
    from app.services.moldy_access_run import KEY, ceiling, continued
    from app.services.tool_request_plan import MAIN_VIEW

    run = await db.scalar(
        select(ConversationRun).where(private_run_predicate(context), ConversationRun.id == run_id)
    )
    if run is None or not await is_main_execution(db, context, run.conversation_id):
        return
    access = {}
    if ceiling(run).preference is None:
        if bound := await continued(db, run):
            access = {KEY: bound.model_dump(mode="json")}
        else:
            access = await _notice_access(db, context)
    run.metadata_json = {**(run.metadata_json or {}), **access, MAIN_VIEW: True}


async def pin_main_read(db: AsyncSession, context: OrgContext, run) -> None:
    from app.agent_runtime.moldy_platform import NAME
    from app.services.returned_turns import returned_turns

    origin = None
    retry = {}
    if (run.metadata_json or {}).get("moldy_result_notice"):
        scope = await returned_turns(db, context, run.conversation_id)
        run.metadata_json = {
            **run.metadata_json,
            **await _notice_access(db, context),
            "moldy_return_sources": scope.readable(run.id),
            "moldy_main_view_v1": True,
        }
        return
    reference_pin = None
    parent = None
    question = (run.metadata_json or {}).get("moldy_fork_question")
    if run.source == "resume" and run.parent_run_id:
        parent = await db.get(ConversationRun, run.parent_run_id)
        if not parent or parent.conversation_id != run.conversation_id:
            return
        reference_pin = (parent.metadata_json or {}).get("moldy_turn_references")
        if reference_pin and (
            parent.user_id != context.user_id
            or parent.org_id != context.org_id
            or parent.tenant_id != context.tenant_id
            or parent.agent_id != run.agent_id
        ):
            raise stale_context()
        choice_id = (parent.metadata_json or {}).get("moldy_selection_input")
        question = (parent.metadata_json or {}).get("moldy_fork_question")
        current_tools = (parent.metadata_json or {}).get("moldy_main_tools_v1") is True
        origin = (parent.metadata_json or {}).get("moldy_fork_origin")
        marker = (parent.metadata_json or {}).get("moldy_fork_branch") or (
            parent.metadata_json or {}
        ).get(NAME)
        if not marker:
            from app.services import moldy_access_run

            if moldy_access_run.KEY in (parent.metadata_json or {}):
                await moldy_access_run.pin(db, context, run, parent)
            if notice := (parent.metadata_json or {}).get("moldy_result_notice"):
                scope = await returned_turns(db, context, run.conversation_id)
                view = (parent.metadata_json or {}).get("moldy_main_view_v1")
                run.metadata_json = {
                    **(run.metadata_json or {}),
                    "moldy_result_notice": notice,
                    "moldy_return_sources": scope.readable(run.id),
                    **({"moldy_main_view_v1": True} if view is True else {}),
                }
            return
    elif run.source in ("edit", "regenerate") and (
        (run.metadata_json or {}).get("moldy_fork_main")
        or (run.metadata_json or {}).get("moldy_fork_input")
    ):
        origin = (run.metadata_json or {}).get("moldy_fork_origin")
        marker = (run.metadata_json or {}).get("moldy_fork_main")
        choice_id = (run.metadata_json or {}).get("moldy_fork_input")
        if not marker or (choice_id and not origin):
            raise stale_context()
        current_tools = True
    elif run.source == "chat" and not (run.metadata_json or {}).get("inbox_source"):
        target = await db.scalar(
            select(MoldyContext).where(
                private_scope_predicate(MoldyContext, context),
                MoldyContext.active.is_(True),
                MoldyContext.purpose == "main",
                MoldyContext.execution_conversation_id == run.conversation_id,
            )
        )
        if not target:
            return
        choice_id = (run.metadata_json or {}).get("queue_input_id")
        if choice_id:
            from app.services.moldy_turn_references import pin

            reference_pin = await pin(db, context, run, choice_id)
        current_tools = True
        marker = MainContext.model_validate(target, from_attributes=True).model_dump(mode="json")
        retry = await _retry_origin(db, context, run, marker)
    else:
        return
    from app.services import moldy_access_run

    await moldy_access_run.pin(db, context, run, parent)
    from app.conversation_gate.decisions import GateRejected
    from app.conversation_gate.policy import read_private_text_policy

    try:
        read_version = (await read_private_text_policy(db, context.tenant_id)).version
    except GateRejected:
        read_version = None
    scope = await returned_turns(db, context, run.conversation_id)
    skill_pins = {}
    if choice_id:
        from app.services.moldy_selections import selected

        if origin:
            await resolve_main_target(
                db, context, run.conversation_id, MainContext.model_validate(marker)
            )
        items = await selected(
            db,
            context,
            run.conversation_id,
            UUID(choice_id),
            receipt=MainContext.model_validate(origin) if origin else None,
        )
        if not items and origin:
            raise stale_context()
        if not items:
            choice_id = None
        else:
            from app.services.moldy_turn_skills import pins

            skill_pins = await pins(db, context, run, items)
            if parent is not None and skill_pins != (parent.metadata_json or {}).get(
                "moldy_turn_instructions", {}
            ):
                raise stale_context()
    run.metadata_json = {
        **(run.metadata_json or {}),
        **({"moldy_selection_input": choice_id} if choice_id else {}),
        **({"moldy_fork_origin": origin} if origin else {}),
        **({"moldy_fork_question": question} if question else {}),
        **({"moldy_turn_instructions": skill_pins} if skill_pins else {}),
        **({"moldy_turn_references": reference_pin} if reference_pin else {}),
        NAME: marker,
        "moldy_context_policy": read_version,
        "moldy_return_sources": scope.readable(run.id),
        "moldy_main_tools_v1": current_tools,
        **({"moldy_proposals_v1": True} if run.source == "chat" else {}),
        **retry,
    }
