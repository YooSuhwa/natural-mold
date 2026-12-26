"""Tie each approved call to its card, subject and original execution scope."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.guarded_arguments import execution_digest
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.models.approval_grant import ApprovalGrant
from app.models.approval_request import ApprovalRequest

if TYPE_CHECKING:
    from app.tool_gateway.approval_targets import ApprovalTarget


def _identity(
    action: Mapping[str, Any], review: Mapping[str, Any], request_id: UUID, index: int
) -> tuple[str, str, ApprovalTarget]:
    from app.tool_gateway.approval_targets import ApprovalTarget, legacy_target

    name = str(action.get("name") or "")
    call_id = (
        action.get("tool_call_id") or review.get("skill_call_id") or f"legacy:{request_id}:{index}"
    )
    snapshot = review.get("approval_target")
    target = ApprovalTarget(**snapshot) if isinstance(snapshot, dict) else legacy_target(name)
    if not isinstance(call_id, str) or not call_id or len(call_id) > 255 or len(name) > 128:
        raise ValueError("invalid_approval_identity")
    return name, call_id, target


async def _room_news_target(
    db: AsyncSession, request: ApprovalRequest, action: Mapping[str, Any]
) -> tuple[str, ApprovalTarget]:
    from app.agent_runtime.room_news_binding import run_news_selection
    from app.agent_runtime.room_news_connection import room_news_request
    from app.approvals.service import ApprovalStale
    from app.conversation_gate.room_news_approval import news_approval_call_id
    from app.models.conversation_run import ConversationRun
    from app.tool_gateway.approval_targets import Subject, current_target

    run = await db.get_one(ConversationRun, request.run_id)
    selection = run_news_selection(run)
    if not selection or not request.subject_user_id:
        raise ApprovalStale("invalid_news_config")
    call_id = news_approval_call_id(action)
    call = room_news_request(selection.tool_id, call_id, action["args"]["query"])
    target, _ = await current_target(
        db,
        Subject(request.tenant_id, request.org_id, request.subject_user_id),
        call.descriptor.resource_key,
        call.arguments,
        definition=call.descriptor.definition_fingerprint,
        destination=call.descriptor.destination_fingerprint,
    )
    return call_id, target


async def issue(
    db: AsyncSession, request: ApprovalRequest, payload: Mapping[str, Any]
) -> list[ApprovalGrant]:
    """Use the original server checkpoint, never a client's display or redacted inputs."""
    from app.approvals.service import approval_actions

    actions = approval_actions(payload) or []
    reviews = payload.get("review_configs") or []
    issued = []
    for index, action in enumerate(actions):
        review = reviews[index] if index < len(reviews) else None
        name, call_id, target = _identity(
            action, review if isinstance(review, Mapping) else {}, request.id, index
        )
        if request.room_assignment_id and name == "naver_search_news":
            call_id, target = await _room_news_target(db, request, action)
        issued.append(
            ApprovalGrant(
                tenant_id=request.tenant_id,
                org_id=request.org_id,
                approval_request_id=request.id,
                action_index=index,
                run_id=request.run_id,
                tool_call_id=call_id,
                call_name=name,
                args_digest=execution_digest(
                    action, review if isinstance(review, Mapping) else {}, call_id
                ),
                policy_hash=request.policy_hash,
                subject_user_id=request.subject_user_id,
                expires_at=request.expires_at,
                **target.identity(),
            )
        )

    db.add_all(issued)
    return issued


async def carry(db: AsyncSession, request: ApprovalRequest, new_run_id: UUID) -> None:
    await db.execute(
        update(ApprovalGrant)
        .where(
            ApprovalGrant.approval_request_id == request.id,
            ApprovalGrant.run_id == request.run_id,
            ApprovalGrant.tenant_id == request.tenant_id,
            ApprovalGrant.status == "pending",
        )
        .values(run_id=new_run_id)
    )


async def recheck_decider(
    db: AsyncSession, request: ApprovalRequest, actor_id: UUID | None
) -> None:
    from app.approvals.service import ApprovalStale

    if actor_id != request.decider_user_id or actor_id is None or request.org_id is None:
        raise ApprovalStale("forbidden")
    await require_private_actor(db, OrgContext(request.org_id, request.tenant_id, actor_id))


def _edited_digest(response: Any, grant: ApprovalGrant) -> str | None:
    from app.approvals.service import digest

    items = response.get("decisions", []) if isinstance(response, Mapping) else []
    if grant.action_index >= len(items):
        return None
    item = items[grant.action_index]
    edit = item.get("edited_action") if isinstance(item, Mapping) else None
    if (
        not isinstance(edit, Mapping)
        or edit.get("name", grant.call_name) != grant.call_name
        or not isinstance(edit.get("args"), Mapping)
    ):
        return None
    return digest(edit["args"])


async def decide(
    db: AsyncSession,
    request: ApprovalRequest,
    response: Any,
    checkpoint: Mapping[str, Any] | None = None,
) -> None:
    grants = list(
        await db.scalars(
            select(ApprovalGrant)
            .where(
                ApprovalGrant.approval_request_id == request.id,
                ApprovalGrant.tenant_id == request.tenant_id,
                ApprovalGrant.run_id == request.run_id,
                ApprovalGrant.status == "pending",
            )
            .with_for_update()
        )
    )
    if not grants and request.kind == "tool" and request.actions:
        from app.approvals.service import args_digest

        original = (
            checkpoint
            if checkpoint and args_digest(checkpoint) == request.args_digest
            else {"action_requests": request.actions}
        )
        grants = await issue(db, request, original)
    decisions = request.decisions or []
    for grant in grants:
        grant.decided_by = request.decided_by
        grant.decided_at = request.decided_at
        choice = decisions[grant.action_index] if grant.action_index < len(decisions) else None
        if request.status == "expired":
            grant.status = "expired"
        elif request.status == "canceled":
            grant.status = "invalidated"
            grant.invalid_reason = "canceled"
        elif choice == "approve":
            grant.status = "approved"
        elif choice == "edit":
            digest = _edited_digest(response, grant)
            if digest:
                grant.status = "edited"
                grant.args_digest = digest
            else:
                grant.status = "invalidated"
                grant.invalid_reason = "edit_changed"
        else:
            grant.status = "rejected"
    if grants:
        await db.flush()


async def restore_checkpoint_calls(
    db: AsyncSession,
    run_id: UUID,
    tenant_id: UUID,
    namespace: str,
    calls: Sequence[Mapping[str, Any]],
    targets: Mapping[str, ApprovalTarget],
) -> None:
    """Bind pre-migration cards only to the verified, unmasked calls of their original node."""
    from langgraph.types import Interrupt

    from app.approvals.service import digest

    interrupt_id = Interrupt.from_ns(None, namespace).id
    approved = digest([[call["name"], call.get("args")] for call in calls])
    card = ApprovalRequest
    rows = await db.scalars(
        select(ApprovalGrant)
        .join(card, card.id == ApprovalGrant.approval_request_id)
        .where(
            card.tenant_id == tenant_id,
            card.resumed_run_id == run_id,
            card.interrupt_id == interrupt_id,
            card.args_digest == approved,
            card.run_id == ApprovalGrant.run_id,
            card.subject_user_id == ApprovalGrant.subject_user_id,
            ApprovalGrant.tenant_id == tenant_id,
            ApprovalGrant.tool_call_id.startswith("legacy:"),
        )
        .with_for_update()
    )
    for grant in rows:
        index = grant.action_index
        if (
            index >= len(calls)
            or grant.tool_call_id != f"legacy:{grant.approval_request_id}:{index}"
        ):
            continue
        call = calls[index]
        call_id = call.get("id")
        if not isinstance(call_id, str) or call_id not in targets:
            continue
        grant.tool_call_id = call_id
        grant.call_name = call["name"]
        if grant.status != "edited":
            grant.args_digest = digest(call.get("args"))
        for field, value in targets[call_id].identity().items():
            setattr(grant, field, value)
    await db.flush()
