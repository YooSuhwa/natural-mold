"""Journal ordinary chat tool dispatch under the run's current owner lock."""

from __future__ import annotations

import hashlib
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Final, Literal
from uuid import UUID

from langgraph.errors import GraphBubbleUp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_recovery.fence import RunFence, lock_run_fence, open_run_session
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt

AUTH_REJECTED: Final = "auth_rejected"
"""A write the provider refused for authentication (3-7): it had no effect, and its
stored auth error result is replayed instead of calling the tool again."""


class ToolRecoveryBlocked(GraphBubbleUp):
    """Abort the graph; a tool error message could invite an unsafe second attempt."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ToolDispatch:
    call_id: str
    tool_name: str
    arguments_sha256: str
    read_only: bool
    child_id: UUID | None = None
    logical_digest: str | None = None
    slot: str | None = None
    delegation_id: UUID | None = None
    main_read: bool = False
    opens_delegation: bool = False

    @property
    def invocation_id(self) -> UUID | None:
        return self.delegation_id or self.child_id

    @property
    def storage_id(self) -> str:
        scope = self.invocation_id
        if scope is None:
            return self.call_id
        return f"child:{scope}:{hashlib.sha256(self.call_id.encode()).hexdigest()}"

    @property
    def effect_kind(self) -> str:
        return "read" if self.read_only else "external_write"


async def reserve_dispatch(fence: RunFence, call: ToolDispatch) -> dict[str, Any] | None:
    """Commit intent before invoking the tool; serialize with both dispatch and handoff.

    A stored result comes back instead of a new dispatch: a completed read's, or the auth
    error result of an ``auth_rejected`` write (whatever the connection flags say).
    """
    async with open_run_session(fence) as db:
        if fence.contract_version is not None:
            from app.services.execution_contract.effects import dispatch_tool

            return await dispatch_tool(db, fence, call)
        await lock_run_fence(db, fence)
        result = await reserve_locked(db, fence, call)
        await db.commit()
        return result


async def reserve_locked(
    db: AsyncSession, fence: RunFence, call: ToolDispatch
) -> dict[str, Any] | None:
    """Caller holds the current generation lock and owns the commit."""
    receipt = await db.get(ConversationRunToolReceipt, (fence.run_id, call.storage_id))
    if receipt is None:
        if fence.generation > 1 and not call.read_only:
            from app.team.tools import local_recovery_call

            if not local_recovery_call(fence, call):
                raise ToolRecoveryBlocked("recovery_tool_not_allowed")
        db.add(
            ConversationRunToolReceipt(
                tenant_id=fence.tenant.tenant_id,
                org_id=fence.tenant.org_id,
                run_id=fence.run_id,
                tool_call_id=call.storage_id,
                tool_name=call.tool_name,
                arguments_sha256=call.arguments_sha256,
                effect_kind=call.effect_kind,
                owner_generation=fence.generation,
                status="started",
            )
        )
    else:
        if (
            receipt.tool_name != call.tool_name
            or receipt.arguments_sha256 != call.arguments_sha256
            or receipt.effect_kind != call.effect_kind
        ):
            raise ToolRecoveryBlocked("tool_receipt_conflict")
        if receipt.status == AUTH_REJECTED:
            if not isinstance(receipt.result_json, dict):
                raise ToolRecoveryBlocked("tool_result_unavailable")
            return receipt.result_json
        if not call.read_only:
            raise ToolRecoveryBlocked("recovery_effect_unconfirmed")
        if receipt.status == "completed":
            if not isinstance(receipt.result_json, dict):
                raise ToolRecoveryBlocked("tool_result_unavailable")
            return receipt.result_json
        if receipt.status != "started" or receipt.owner_generation >= fence.generation:
            raise ToolRecoveryBlocked("tool_call_in_progress")
        receipt.owner_generation = fence.generation
    return None


async def confirm_dispatch(
    fence: RunFence,
    call: ToolDispatch,
    result: dict[str, Any] | None,
    *,
    status: Literal["completed", "auth_rejected"] = "completed",
) -> None:
    """Close the started receipt; ``auth_rejected`` keeps the auth error result the model
    received (``result``) for a later recovery generation of the run."""
    async with open_run_session(fence) as db:
        await lock_run_fence(db, fence)
        await confirm_locked(db, fence, call, result, status)
        if fence.contract_version is not None:
            from app.services.execution_contract.effects import complete_tool

            await complete_tool(db, fence, call, status)
        await db.commit()


async def confirm_locked(
    db: AsyncSession,
    fence: RunFence,
    call: ToolDispatch,
    result: dict[str, Any] | None,
    status: str,
) -> None:
    receipt = await db.get(ConversationRunToolReceipt, (fence.run_id, call.storage_id))
    if (
        receipt is None
        or receipt.owner_generation != fence.generation
        or receipt.tool_name != call.tool_name
        or receipt.effect_kind != call.effect_kind
        or receipt.status != "started"
        or receipt.arguments_sha256 != call.arguments_sha256
    ):
        raise ToolRecoveryBlocked("tool_receipt_conflict")
    receipt.result_json = result
    receipt.status = status


async def blocking_receipt_code(
    db: AsyncSession,
    run_id: UUID,
    *,
    completed_call_ids: Collection[str] = (),
    team_fence: RunFence | None = None,
    recovery_run: ConversationRun | None = None,
    pending_call_ids: Collection[str] = (),
) -> str | None:
    """Run inside the scoped takeover transaction with the run row locked.

    An ``auth_rejected`` write had no effect; like a completed read, it continues only with
    its stored result or the committed checkpoint's.
    """
    receipt = ConversationRunToolReceipt
    rows = await db.execute(
        select(
            receipt.tool_call_id, receipt.effect_kind, receipt.status, receipt.result_json.is_(None)
        ).where(receipt.run_id == run_id)
    )
    local = frozenset()
    if team_fence and team_fence.run_id == run_id:
        from app.team.replay import recovery_results

        local = await recovery_results(db, team_fence)
    images = None
    confirmed = set(completed_call_ids)
    missing = False
    for call_id, effect, status, missing_result in rows:
        if (
            call_id in local
            and effect == "external_write"
            and status == "completed"
            and not missing_result
        ):
            continue
        if effect != "read" and status != AUTH_REJECTED:
            if (
                status == "started"
                and recovery_run is not None
                and recovery_run.id == run_id
                and call_id in pending_call_ids
                and call_id not in confirmed
            ):
                from app.services.skill_handoff import pending_images

                if images is None:
                    images = await pending_images(db, recovery_run)
                if call_id in images:
                    continue
            if status == "completed" and not missing_result:
                from app.skills.execution.skill_dispatch import can_restore

                if await can_restore(db, run_id, call_id):
                    continue
            return "recovery_effect_unconfirmed"
        if status in ("completed", AUTH_REJECTED) and missing_result and call_id not in confirmed:
            missing = True
    return "tool_result_unavailable" if missing else None
