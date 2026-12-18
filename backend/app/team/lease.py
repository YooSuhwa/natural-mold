from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar

from app.agent_runtime.delegated_child_control import active_child
from app.agent_runtime.lease_dispatch_permit import (
    DispatchDeniedError,
    SessionFactory,
    open_dispatch_permit,
)
from app.agent_runtime.runtime_config import PreparedRunLease
from app.agent_runtime.runtime_effective_capabilities import (
    CapabilityDescriptor,
    EffectiveCapabilityCensus,
)
from app.chat_recovery.fence import current_run_fence

current_lease: ContextVar[PreparedRunLease | None] = ContextVar("team_lease", default=None)


@contextmanager
def admitted(
    lease: PreparedRunLease,
    census: EffectiveCapabilityCensus,
    descriptor: CapabilityDescriptor,
    archived: bool,
) -> Iterator[None]:
    fence = current_run_fence()
    child = active_child()
    from app.team.split import child_scope

    split = child_scope.get()
    dynamic = split and split.dynamic
    binding = lease.binding
    if (
        archived
        or not fence
        or fence.contract_version != 1
        or (binding.independent_job and (child or census.participant != "root"))
        or binding.room_context
        or binding.run_id != fence.run_id
        or binding.conversation_id != fence.conversation_id
        or (binding.tenant_id, binding.org_id, binding.user_id)
        != (fence.tenant.tenant_id, fence.tenant.org_id, fence.tenant.user_id)
        or descriptor.access_class != "live_application_resource"
        or descriptor.resource_arg != "__team_conversation"
        or census.preloaded_resources.get(descriptor.name)
        != frozenset({str(binding.conversation_id)})
        or census.participant not in binding.participant_paths
        or (
            child
            and (
                not child.lifecycle.session_scope
                or dict(fence.child_paths).get(census.participant) != child.lifecycle.child_agent_id
            )
        )
        or (
            split
            and (
                split.path != census.participant
                or split.lease.token != lease.token
                or split.fence != fence
            )
        )
        or (not child and not dynamic and census.participant != "root")
    ):
        raise DispatchDeniedError("team_unavailable")
    token = current_lease.set(lease)
    try:
        yield
    finally:
        current_lease.reset(token)


@asynccontextmanager
async def input_permit(
    lease: PreparedRunLease, census: EffectiveCapabilityCensus, session_factory: SessionFactory
) -> AsyncIterator[None]:
    desc = census.tool_descriptors["reply_team_message"]
    async with open_dispatch_permit(
        lease,
        kind="tool",
        descriptor_id=desc.descriptor_id,
        allowed_descriptors=lease.descriptor_ids,
        session_factory=session_factory,
    ) as permit:
        with admitted(lease, census, desc, permit.archived_bypass):
            yield
