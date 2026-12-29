from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import RunFence, lock_run_fence
from app.error_codes import conversation_not_found
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.schemas.chat_resource_context import FrozenChatResourceContext
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.chat_resource_context_payload import (
    frozen_resource_context_from_payload,
    resource_context_text,
)
from app.services.moldy_context import stale_context


async def _input(
    db: AsyncSession,
    context: OrgContext,
    run: ConversationRun,
    input_id: str,
) -> ConversationRunInput | None:
    return await db.scalar(
        select(ConversationRunInput)
        .where(
            ConversationRunInput.id == UUID(input_id),
            ConversationRunInput.agent_id == run.agent_id,
            ConversationRunInput.conversation_id == run.conversation_id,
            owned_input_predicate(context),
            ConversationRunInput.source == "chat",
        )
        .execution_options(populate_existing=True)
    )


async def pin(
    db: AsyncSession,
    context: OrgContext,
    run: ConversationRun,
    input_id: str,
) -> dict[str, str] | None:
    queued = await _input(db, context, run, input_id)
    if queued is None:
        return None
    frozen = frozen_resource_context_from_payload(queued.input_payload)
    if frozen is None or all(item.document and not item.annotations for item in frozen.resources):
        return None
    return {
        "input_id": str(queued.id),
        "origin_id": str(run.id),
        "digest": ag_ui_request_digest(frozen.model_dump(mode="json")),
    }


async def references(db: AsyncSession, fence: RunFence) -> str:
    from app.authz.conversation_scope import require_private_conversation
    from app.conversation_gate.policy import read_private_text_policy
    from app.conversation_gate.web_content import checked_references
    from app.services.chat_resource_context import ChatResourceContextResolver
    from app.services.chat_resource_context_sources import ResourceContextScope
    from app.services.moldy_context import is_main_execution
    from app.skills.execution import execution_plans

    if (
        not (fence.contract_version == 1 and fence.main_tool_owner and fence.reference_input_id)
        or fence.result_notice
    ):
        raise conversation_not_found()
    actor, _, _ = await execution_plans.authorize(db, fence, "read")
    run = await lock_run_fence(db, fence)
    meta = run.metadata_json or {}
    expected = meta.get("moldy_turn_references")
    if not (
        isinstance(expected, dict)
        and expected.get("input_id") == fence.reference_input_id
        and meta.get("moldy_platform_read")
        and meta.get("moldy_main_tools_v1") is True
        and run.agent_id == actor.actor_agent_id == fence.main_tool_owner
        and run.conversation_id == fence.conversation_id
        and await is_main_execution(db, fence.tenant, run.conversation_id)
    ):
        raise conversation_not_found()
    await require_private_conversation(db, run.conversation_id, fence.tenant)
    queued = await _input(db, fence.tenant, run, fence.reference_input_id)
    if not (
        queued
        and queued.status == "claimed"
        and queued.run_id
        and str(queued.run_id) == expected.get("origin_id")
        and (run.source == "resume" or queued.run_id == run.id)
    ):
        raise stale_context()
    frozen = frozen_resource_context_from_payload(queued.input_payload)
    if not frozen or expected.get("digest") != ag_ui_request_digest(frozen.model_dump(mode="json")):
        raise stale_context()
    scope = ResourceContextScope(fence.tenant, fence.main_tool_owner, run.conversation_id)
    await ChatResourceContextResolver(db, scope).reauthorize(frozen)
    policy = await read_private_text_policy(db, fence.tenant.tenant_id)
    checked = await checked_references(policy, frozen, direction="egress")
    await lock_run_fence(db, fence)
    return resource_context_text(FrozenChatResourceContext.model_validate(checked))


async def earlier(db: AsyncSession, fence: RunFence, turns: list[dict]) -> dict[str, str]:
    """Give each earlier question the stored references it was sent with, if still readable."""
    from fastapi import HTTPException

    from app.conversation_gate.policy import read_private_text_policy
    from app.conversation_gate.web_content import checked_references
    from app.services.chat_resource_context import ChatResourceContextResolver
    from app.services.chat_resource_context_errors import ResourceContextNotFoundError
    from app.services.chat_resource_context_sources import ResourceContextScope
    from app.skills.execution import execution_plans

    agent_id = fence.main_tool_owner or fence.main_view
    pinned = {
        pin["input_id"]: pin
        for meta in turns
        if isinstance(pin := meta["moldy_turn_references"], dict)
    }
    pinned.pop(fence.reference_input_id, None)
    if not pinned or not agent_id:
        return {}
    await execution_plans.authorize(db, fence, "read")
    run = await lock_run_fence(db, fence)
    policy = await read_private_text_policy(db, fence.tenant.tenant_id)
    scope = ResourceContextScope(fence.tenant, agent_id, run.conversation_id)
    placed: dict[str, str] = {}
    for question, pin in pinned.items():
        queued = await _input(db, fence.tenant, run, question)
        if not queued or str(queued.run_id) != pin["origin_id"]:
            continue
        try:
            frozen = frozen_resource_context_from_payload(queued.input_payload)
            if not frozen or pin["digest"] != ag_ui_request_digest(frozen.model_dump(mode="json")):
                continue
            await ChatResourceContextResolver(db, scope).reauthorize(frozen)
            checked = await checked_references(policy, frozen, direction="egress")
            placed[question] = resource_context_text(
                FrozenChatResourceContext.model_validate(checked)
            )
        except (ResourceContextNotFoundError, ValueError):
            continue
        except (AppError, HTTPException) as exc:
            if (exc.status if isinstance(exc, AppError) else exc.status_code) >= 500:
                raise
    return placed
