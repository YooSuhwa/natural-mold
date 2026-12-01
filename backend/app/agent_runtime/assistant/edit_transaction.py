"""Pin durable Assistant write transactions to their executing worker."""

from datetime import UTC, datetime
from itertools import chain
from uuid import UUID

from sqlalchemy import event, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.authz.org_context import OrgContext
from app.chat_recovery.fence import RunOwnershipLost, current_run_fence, run_fence_statement
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.agent_trigger import AgentTrigger
from app.models.mcp_tool import AgentMcpToolLink
from app.models.skill import AgentSkillLink
from app.models.tool import AgentToolLink

ASSISTANT_EDIT_RESULT = "assistant_edit_result"
_CHILDREN = (AgentToolLink, AgentMcpToolLink, AgentSkillLink, AgentTrigger)


def watch_assistant_edit(
    db: AsyncSession, conversation_id: UUID, agent_id: UUID, context: OrgContext
) -> None:
    fence = current_run_fence()
    if (
        fence is None
        or fence.conversation_id != conversation_id
        or (fence.tenant.user_id, fence.tenant.org_id, fence.tenant.tenant_id)
        != (context.user_id, context.org_id, context.tenant_id)
    ):
        raise RunOwnershipLost("Assistant write does not belong to the active conversation worker")

    def changed(session: Session) -> bool:
        for item in chain(session.new, session.dirty, session.deleted):
            if isinstance(item, Agent):
                target = item.id == agent_id
            elif isinstance(item, AgentSubAgentLink):
                target = item.parent_agent_id == agent_id
            else:
                target = isinstance(item, _CHILDREN) and item.agent_id == agent_id
            if target and (
                item in session.new or item in session.deleted or session.is_modified(item)
            ):
                return True
        return False

    flushed: set[SessionTransaction] = set()

    def remember_changes(session: Session, *_args: object) -> None:
        transaction = session.get_nested_transaction() or session.get_transaction()
        if transaction is not None and changed(session):
            flushed.add(transaction)

    def forget_rolled_back_changes(_session: Session, rolled_back: SessionTransaction) -> None:
        def inside_rollback(transaction: SessionTransaction | None) -> bool:
            while transaction is not None:
                if transaction is rolled_back:
                    return True
                transaction = transaction.parent
            return False

        flushed.difference_update(
            {transaction for transaction in flushed if inside_rollback(transaction)}
        )

    def publish_revision(session: Session) -> None:
        if session.in_nested_transaction() or not (flushed or changed(session)):
            return
        with session.no_autoflush:
            run = session.scalar(run_fence_statement(fence))
            if run is None:
                raise RunOwnershipLost("Assistant write lost its conversation worker")
            revision = datetime.now(UTC)
            # Flush first so a scalar Agent write cannot overwrite this revision
            # with its default on-update timestamp.
            session.flush()
            session.execute(
                update(Agent)
                .where(Agent.id == agent_id, Agent.tenant_id == context.tenant_id)
                .values(updated_at=revision.replace(tzinfo=None))
            )
            run.metadata_json = {
                **(run.metadata_json or {}),
                ASSISTANT_EDIT_RESULT: {
                    "agent_id": str(agent_id),
                    "revision": revision.isoformat(),
                },
            }
        flushed.clear()

    event.listen(db.sync_session, "before_flush", remember_changes)
    event.listen(db.sync_session, "before_commit", publish_revision)
    event.listen(db.sync_session, "after_soft_rollback", forget_rolled_back_changes)
