"""A synthetic, long-lived 1:1 run for measuring the real AG-UI read endpoint.

Each complete assistant message follows the runtime's native output inspection,
committed journal writer, and HTTP recipient projector. No language model is
invoked by this fixture. The companion chat probe measures normal web turns.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from app.agent_runtime.langgraph_event_delivery import ProtocolEventDelivery
from app.agent_runtime.protocol_events import stored_protocol_event
from app.authz.org_context import OrgContext, resolve_org_context
from app.conversation_gate import JOURNAL_POLICY_VERSION
from app.conversation_gate.policy import GatePolicy
from app.database import engine, identity_scope, tenant_session
from app.dependencies import CurrentUser
from app.guardrails.pinning import pin_run_guardrails
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.user import User
from app.services import conversation_run_service, trace_storage
from app.services.ag_ui_read_target import resolve_web_read_policy
from sqlalchemy import select, text

_DATABASE = "moldy_e2e_scripted_rooms_baseline"
_WORKER = "rooms-baseline-writer"


class JournalFixture:
    def __init__(
        self, conversation_id: UUID, run_id: UUID, context: OrgContext, policy: GatePolicy | None
    ) -> None:
        self.conversation_id = str(conversation_id)
        self.public_id = str(run_id)
        self.policy_version = policy.version if policy is not None else None
        self._conversation_id = conversation_id
        self._run_id = run_id
        self._context = context
        self._seq = 0
        self._checked_events: list[dict[str, object]] = []
        self._delivery = ProtocolEventDelivery(
            run_id=self.public_id,
            thread_id=self.conversation_id,
            output_policy=policy,
            trace_sink=self._checked_events,
        )

    async def append(self) -> tuple[str, float]:
        """Return the exact projected marker and its PostgreSQL commit time (Unix seconds)."""
        self._seq += 1
        marker = f"rooms-probe-{self._seq}"
        event = stored_protocol_event(
            run_id=self.public_id,
            thread_id=self.conversation_id,
            seq=self._seq,
            method="messages",
            data={"type": "ai", "id": f"reply-{self._seq}", "content": marker},
        )
        await self._delivery.emit(event)
        if len(self._checked_events) != 1:
            raise RuntimeError("Expected one inspected, complete model message")
        checked = self._checked_events.pop()
        if checked.get(JOURNAL_POLICY_VERSION) != self.policy_version:
            raise RuntimeError("Native output pin differs from the published trial policy")
        async with tenant_session(self._context) as db:
            await trace_storage.append_events(
                db,
                conversation_id=self._conversation_id,
                assistant_msg_id=self.public_id,
                events_chunk=[checked],
            )
            xid = await db.scalar(text("SELECT pg_current_xact_id()::xid::text"))
            await db.commit()
            committed = await db.scalar(
                text("SELECT pg_xact_commit_timestamp(CAST(CAST(:xid AS text) AS xid))"),
                {"xid": xid},
            )
            if committed is None:
                raise RuntimeError("Missing commit timestamp for the journal write")
            return marker, committed.timestamp()

    async def close(self) -> None:
        await self._delivery.close()
        async with tenant_session(self._context) as db:
            run = await db.get(ConversationRun, self._run_id, with_for_update=True)
            if run is None or run.status != "running" or run.worker_instance_id != _WORKER:
                raise RuntimeError("Benchmark lost ownership of its fixture")
            await trace_storage.finalize_turn(
                db, assistant_msg_id=self.public_id, conversation_id=self._conversation_id
            )
            await conversation_run_service.transition_run(db, run, "completed")
            await db.commit()


async def start(agent_id: str, *, enforced: bool, user_id: str) -> JournalFixture:
    if engine.url.database != _DATABASE or engine.url.host not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("The Rooms baseline fixture requires its own loopback database")
    uid = UUID(user_id)
    async with tenant_session(None) as db, identity_scope(db, uid):
        user = await db.get(User, uid)
        if user is None:
            raise RuntimeError("Missing benchmark user")
        actor = CurrentUser(
            id=user.id, email=user.email, name=user.name, is_super_user=user.is_super_user
        )
        context = await resolve_org_context(db, actor, cookie=None)
    async with tenant_session(context) as db:
        agent = await db.scalar(
            select(Agent).where(
                Agent.id == UUID(agent_id),
                Agent.org_id == context.org_id,
                Agent.user_id == context.user_id,
            )
        )
        if agent is None or agent.runtime_profile != "standard":
            raise RuntimeError("Expected the benchmark owner's standard web chat agent")
        conversation = Conversation(
            agent_id=agent.id,
            user_id=context.user_id,
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            source="ui",
            last_activity_at=datetime.now(UTC),
            agent_name_snapshot=agent.name,
        )
        db.add(conversation)
        await db.flush()
        web, published = await resolve_web_read_policy(db, conversation, context)
        mode = published.mode if published is not None else "off"
        if not web or mode != ("enforce" if enforced else "off"):
            raise RuntimeError(f"Unexpected web policy mode for the trial: {mode}")
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=agent.id,
            context=context,
            source="chat",
            input_preview=None,
        )
        await conversation_run_service.transition_run(
            db, run, "running", worker_instance_id=_WORKER
        )
        pinned = await pin_run_guardrails(
            db,
            run_id=run.id,
            conversation_id=conversation.id,
            context=context,
            agent_id=agent.id,
            runtime_profile=agent.runtime_profile,
            resume=False,
            admission_policy=published,
        )
        if pinned.conversation_gate != published:
            raise RuntimeError("Run writer and recipient have different policy snapshots")
        return JournalFixture(conversation.id, run.id, context, pinned.conversation_gate)
