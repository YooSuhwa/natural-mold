"""Carry the worker's already checked chat response across the task handoff."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID

from langgraph.types import Command

from app.agent_runtime.runtime_config import AgentConfig
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import current_run_fence
from app.services.ag_ui_request_digest import ag_ui_request_digest


@dataclass(frozen=True, slots=True)
class _Admission:
    run_id: UUID
    parent: UUID | None
    context: OrgContext
    thread: str
    agent: str | None
    checkpoint: str | None
    digest: str


_current = ContextVar[_Admission | None]("admitted_chat_resume", default=None)


@contextmanager
def admitted_resume(
    run_id: UUID, cfg: AgentConfig, response: object, *, parent: UUID | None
) -> Iterator[None]:
    """Enter only after the response and approval ownership have been validated."""
    admission = _Admission(
        run_id,
        parent,
        cfg.org_context,
        cfg.thread_id,
        cfg.agent_id,
        cfg.checkpoint_id,
        ag_ui_request_digest(response),
    )
    token = _current.set(admission)
    try:
        yield
    finally:
        _current.reset(token)


def matches_resume(cfg: AgentConfig, run_id: str | None, command: Command) -> bool:
    admission = _current.get()
    fence = current_run_fence()
    return bool(
        admission
        and fence
        and fence.contract_version == 1
        and admission.parent is not None
        and admission.parent == fence.resume_parent
        and admission.run_id == fence.run_id
        and str(fence.run_id) == run_id
        and admission.thread == cfg.thread_id == str(fence.conversation_id)
        and cfg.org_context == admission.context
        and admission.context.tenant_id == fence.tenant.tenant_id
        and admission.context.org_id == fence.tenant.org_id
        and admission.context.user_id == fence.tenant.user_id
        and admission.agent == cfg.agent_id
        and admission.checkpoint == cfg.checkpoint_id
        and command.resume is not None
        and command == Command(resume=command.resume)
        and ag_ui_request_digest(command.resume) == admission.digest
    )
