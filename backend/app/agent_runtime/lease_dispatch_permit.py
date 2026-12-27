"""Per-dispatch authority permit for prepared leases (parent Task 10, internal I12).

Before every provider send, tool dispatch, backend call and child launch, a
fresh short transaction takes the canonical parent locks (Tenant ->
Organization -> owner TenantMember -> owner OrganizationMember -> User) and
requires an active Tenant and both active owner memberships for the lease's
exact binding. Only Organization ``archived`` is bypassed, and only for the
exact live lease.

The authority transaction commits a Room supplement's dispatch receipt when
the provider will receive a new requester instruction. Other dispatches
roll back their read transaction. Both release the locks and connection before
yielding the permit for the external provider, tool or child call.

Parent-contract interpretation ("a serialized permit under these locks so
archive and membership mutation have a deterministic winner"): the winner is
decided at the permit's lock acquisition. A Tenant suspension, membership
revocation or archive committed before the permit acquires its locks is
observed by it (deny, or exact-lease archive bypass); one committed after the
permit released its locks is not visible to the in-flight leaf, which
completes, and is observed by the very next dispatch boundary. Writers
(archive, suspension, membership mutation) therefore wait at most one short
authority transaction, never a provider/tool call.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_registry import (
    LeaseState,
    PreparedRunLeaseError,
    get_prepared_run_registry,
)
from app.agent_runtime.runtime_config import PreparedRunLease
from app.authz.execution_lock_cursor import ExecutionProofError
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.chat_recovery.fence import current_run_fence
from app.exceptions import AppError

PermitKind = Literal["provider", "tool", "backend", "child_launch", "child_control", "summary"]
SessionFactory = Callable[[], AsyncSession]

DESCRIPTOR_NOT_PREPARED = "descriptor_not_prepared"


class DispatchDeniedError(PermissionError):
    """A leaf dispatch was refused; the graph must terminalize without the call."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class DispatchPermit:
    kind: PermitKind
    descriptor_id: str
    archived_bypass: bool


def _context(lease: PreparedRunLease) -> OrgContext:
    binding = lease.binding
    return OrgContext(org_id=binding.org_id, tenant_id=binding.tenant_id, user_id=binding.user_id)


@asynccontextmanager
async def open_dispatch_permit(
    lease: PreparedRunLease,
    *,
    kind: PermitKind,
    descriptor_id: str,
    allowed_descriptors: frozenset[str],
    session_factory: SessionFactory,
) -> AsyncIterator[DispatchPermit]:
    """Prove fresh canonical authority, release it, then admit exactly one leaf."""

    if descriptor_id not in allowed_descriptors:
        raise DispatchDeniedError(DESCRIPTOR_NOT_PREPARED)
    registry = get_prepared_run_registry()
    if registry.state(lease.binding.run_id) not in (LeaseState.ACTIVE, LeaseState.DISPATCHING):
        raise DispatchDeniedError("prepared_run_lease_missing")
    binding = lease.binding
    if binding.independent_job and kind in {"child_launch", "child_control"}:
        raise DispatchDeniedError("independent_job_depth_exceeded")
    context = _context(lease)
    async with session_factory() as db:
        reserved = False
        try:
            if (room := binding.room_context) is not None:
                from app.agent_runtime.room_credentials import (
                    prepared_room_actor_policy,
                    prepared_room_model_id,
                    recheck_room_actor,
                )
                from app.authz.room_execution_scope import recheck_room_execution

                policy = prepared_room_actor_policy(lease, kind=kind, descriptor_id=descriptor_id)
                await recheck_room_execution(
                    db,
                    room,
                    before_model=kind in {"provider", "summary"},
                    before_tool=kind not in {"provider", "summary"},
                    model_id=prepared_room_model_id(policy, descriptor_id),
                )
                await recheck_room_actor(db, room, policy)
                if kind in {"provider", "summary"}:
                    from app.conversation_gate.room_model_materials import recheck_material_bytes

                    await recheck_material_bytes(db, room)
            if binding.independent_job:
                from app.authz.independent_job_execution import authorize_independent_job_execution

                if not await authorize_independent_job_execution(
                    db,
                    run_id=binding.run_id,
                    conversation_id=binding.conversation_id,
                    context=context,
                ):
                    raise DispatchDeniedError("independent_job_unavailable")
            if (fence := current_run_fence()) and fence.contract_version is not None:
                from app.chat_recovery.fence import authorize_boundary

                if binding.run_id != fence.run_id:
                    raise DispatchDeniedError("prepared_run_scope")
                parts = descriptor_id.split(":", 2)
                path = (
                    parts[1] if len(parts) > 1 and parts[1] in binding.participant_paths else None
                )
                await authorize_boundary(
                    db, fence, "model" if kind == "provider" else "send", participant_path=path
                )
            proof = await acquire_execution_proof(
                db,
                room or context,
                lease=None if binding.independent_job or room is not None else lease,
            )
            if fence and fence.contract_version is not None:
                from app.chat_recovery.fence import lock_run_fence

                await lock_run_fence(db, fence)
            if room is not None:
                from app.agent_runtime.room_clock_approval import recheck_locked_clock
                from app.agent_runtime.room_news_access import recheck_locked_news

                await recheck_locked_clock(db, room, policy.tools)
                await recheck_locked_news(db, room, policy.tools)
                if kind in {"provider", "summary"}:
                    from app.conversation_gate.room_model_materials import recheck_locked_materials

                    await recheck_locked_materials(db, room)
                from app.conversation_gate.room_model_supplements import lock_room_dispatch_owner

                if (room.run_id, room.conversation_id) != (binding.run_id, binding.conversation_id):
                    raise DispatchDeniedError("prepared_run_scope")
                await lock_room_dispatch_owner(db, room, current_run_fence())
            registry.acquire(binding, token=lease.token, digest=lease.digest)
            if room is not None and kind == "provider":
                from app.conversation_gate.room_model_supplements import reserve_locked_supplements

                reserved = await reserve_locked_supplements(db, room)
        except AppError as error:
            await db.rollback()
            code = (
                "organization_archived" if error.code == "organization_unavailable" else error.code
            )
            raise DispatchDeniedError(code) from None
        except (ExecutionProofError, PreparedRunLeaseError) as error:
            await db.rollback()
            raise DispatchDeniedError(error.code) from None
        permit = DispatchPermit(kind, descriptor_id, proof.archived_bypass)
        if reserved:
            await db.commit()
        else:
            await db.rollback()
    yield permit
