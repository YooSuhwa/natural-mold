"""Publish human Room posts and append explicit revisions without changing ongoing work."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import (
    AdmittedRoomText,
    RoomTextScope,
    admitted_room_text,
    admitted_room_text_digest,
    bind_room_message,
    inspect_room_text,
    read_room_text_policy,
)
from app.models.agent import Agent
from app.models.room_automation import RoomAutomation, RoomAutomationEvent
from app.models.room_journal import RoomCommandReceipt
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.models.user import User
from app.schemas.room_message_commands import RoomEdit, RoomHide, RoomMessageCommand, RoomPost
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.room_authors import inspect_display_names
from app.services.room_journal import append_event
from app.services.room_message_command_access import MessageAccess, require_message_writable
from app.services.room_message_versions import append_message_version
from app.services.room_work import admit_room_request, create_room_request


@dataclass(frozen=True, slots=True)
class PreparedMessage:
    proof: AdmittedRoomText
    author_name: str | None
    names_digest: str | None


async def _selected_names(
    db: AsyncSession, actor: OrgContext, command: RoomPost
) -> tuple[str, list[str], str]:
    """Read only identities just authorized as the post's author or explicit recipients."""
    users = {actor.user_id, *command.ids("user")}
    people = dict(
        (
            await db.execute(
                select(User.id, func.coalesce(func.nullif(User.display_name, ""), User.name)).where(
                    User.id.in_(users), User.is_active.is_(True)
                )
            )
        )
        .tuples()
        .all()
    )
    if people.keys() != users:
        raise room_not_found()
    agents: dict[UUID, str] = {}
    if targets := command.ids("agent"):
        agents = dict(
            (
                await db.execute(
                    select(Agent.id, Agent.name).where(
                        Agent.id.in_(targets),
                        Agent.tenant_id == actor.tenant_id,
                        Agent.org_id == actor.org_id,
                        Agent.archived_at.is_(None),
                    )
                )
            )
            .tuples()
            .all()
        )
        if agents.keys() != set(targets):
            raise room_not_found()
    recipients = [(people if r.kind == "user" else agents)[r.id] for r in command.recipient_ids]
    author = people[actor.user_id]
    return author, recipients, ag_ui_request_digest([author, recipients])


async def prepare_message(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomMessageCommand,
    access: MessageAccess,
    command_digest: str,
) -> PreparedMessage | None:
    require_message_writable(access, command)
    if not isinstance(command, (RoomPost, RoomEdit)):
        return None
    policy = await read_room_text_policy(db, actor.tenant_id)
    author = None
    recipients: list[str] = []
    names_digest = None
    if isinstance(command, RoomPost):
        message_id = uuid4()
        thread_id = access.reply_thread_id or message_id
        target_ids = command.ids("agent")
        version = 1
        mention_ids = command.ids("user")
        reply_message = None if access.reply_is_result else command.reply_to_message_id
        reply_result = command.reply_to_message_id if access.reply_is_result else None
        author, recipients, names_digest = await _selected_names(db, actor, command)
    else:
        if access.message is None or access.version is None:
            raise room_not_found()
        message_id = access.message.id
        thread_id = access.message.thread_id
        target_ids = tuple(sorted(UUID(target) for target in access.version.target_agent_ids))
        version = command.expected_version + 1
        mention_ids = tuple(sorted(UUID(x) for x in access.version.mentioned_user_ids))
        reply_message = access.message.reply_to_message_id
        reply_result = access.message.reply_to_result_id
    scope = RoomTextScope(
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=room_id,
        actor_user_id=actor.user_id,
        member_period_id=access.period_id,
        command_id=command.client_request_id,
        command_digest=command_digest,
        operation="post" if isinstance(command, RoomPost) else "edit",
        target_id=message_id,
        target_version=version,
        audience="room",
        thread_id=thread_id,
        target_agent_ids=target_ids,
        mentioned_user_ids=mention_ids,
        reply_to_message_id=reply_message,
        reply_to_result_id=reply_result,
    )
    # All references needed after inspection are immutable values. A slow detector
    # must not retain the database connection or any command/execution lock.
    await db.rollback()
    proof = await inspect_room_text(scope, policy, command.text)
    name = None
    if author is not None:
        names = await inspect_display_names(policy, [author, *recipients])
        if any(not names[value] for value in recipients):
            raise room_not_found()
        name = names[author]
    return PreparedMessage(proof, name, names_digest)


async def _files(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    message: RoomMessage,
    version: int,
    command: RoomMessageCommand,
) -> list[UUID]:
    if isinstance(command, RoomPost):
        file_ids, output = command.file_version_ids, command.result_file_format
    elif isinstance(command, RoomEdit):
        from app.services.room_file_materials import message_file_ids, message_file_output_format

        file_ids = await message_file_ids(
            db, actor, room_id=message.room_id, message_id=message.id, message_version=version - 1
        )
        output = await message_file_output_format(
            db, actor, room_id=message.room_id, message_id=message.id, message_version=version - 1
        )
    else:
        return []
    if file_ids:
        from app.services.room_file_materials import pin_message_files

        await pin_message_files(
            db,
            actor,
            room_id=message.room_id,
            message_id=message.id,
            message_version=version,
            file_version_ids=file_ids,
            authz=authz,
        )
    if output:
        from app.services.room_file_materials import pin_file_output

        await pin_file_output(
            db,
            actor,
            room_id=message.room_id,
            message_id=message.id,
            message_version=version,
            result_file_format=output,
        )
    return file_ids


async def apply_message(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomMessageCommand,
    access: MessageAccess,
    prepared: PreparedMessage | None,
    receipt: RoomCommandReceipt,
    *,
    automation: tuple[RoomAutomationEvent, RoomAutomation] | None = None,
) -> dict[str, object]:
    require_message_writable(access, command)
    proof = prepared.proof if prepared else None
    body = digest = None
    message, previous = access.message, access.version
    if proof is not None:
        if proof.scope.command_digest != receipt.request_digest:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        body = await admitted_room_text(db, proof.scope, proof)
        digest = admitted_room_text_digest(proof.scope, proof)
    if isinstance(command, RoomPost):
        if proof is None or prepared is None or body is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        if proof.scope.thread_id != (access.reply_thread_id or proof.scope.target_id):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        _, _, current_names = await _selected_names(db, actor, command)
        if prepared.names_digest != current_names:
            raise GateRejected(GateReason.STALE_POLICY)
        message = RoomMessage(
            id=proof.scope.target_id,
            room_id=room_id,
            org_id=actor.org_id,
            tenant_id=actor.tenant_id,
            member_period_id=access.period_id,
            author_user_id=actor.user_id,
            author_kind="human",
            author_name_snapshot=prepared.author_name,
            client_request_id=str(command.client_request_id),
            body=body,
            reply_to_message_id=None if access.reply_is_result else command.reply_to_message_id,
            reply_to_result_id=command.reply_to_message_id if access.reply_is_result else None,
            thread_id=proof.scope.thread_id,
            target_agent_ids=[str(x) for x in command.ids("agent")],
        )
        bind_room_message(message, proof.scope, proof)
        db.add(message)
        await db.flush()
        state, expected = "posted", 0
        agents, people = list(command.ids("agent")), list(command.ids("user"))
    else:
        if message is None or previous is None:
            raise room_not_found()
        state = (
            "edited"
            if isinstance(command, RoomEdit)
            else "hidden"
            if isinstance(command, RoomHide)
            else "deleted"
        )
        expected = command.expected_version
        if proof is not None and (
            proof.scope.target_id != message.id
            or proof.scope.thread_id != message.thread_id
            or proof.scope.target_version != expected + 1
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        agents = [UUID(x) for x in previous.target_agent_ids]
        people = [UUID(x) for x in previous.mentioned_user_ids]
    policy = proof.policy if proof else None
    revision = await append_message_version(
        db,
        actor,
        message=message,
        expected_version=expected,
        body=body,
        state=state,
        receipt=receipt,
        admission=proof,
        policy_version=policy.version if policy else None,
        policy_semantic_digest=room_policy_semantic_digest(policy) if policy else None,
        detector_version=policy.detector_version if policy else None,
        target_agent_ids=agents,
        mentioned_user_ids=people,
        body_digest=digest,
        moderation_reason=command.reason if isinstance(command, RoomHide) else None,
    )
    files = await _files(db, actor, authz, message, revision.version, command)
    if isinstance(command, RoomPost):
        request_id = uuid5(message.id, "request") if agents or command.request_agent else None
    else:
        request_id = await db.scalar(
            select(RoomRequest.id).where(
                RoomRequest.room_id == room_id, RoomRequest.message_id == message.id
            )
        )
    # The post is visible atomically with its request and any eligible inbox input.
    # The journal's deferred FK allows the synchronous dispatch to see its origin.
    event = await append_event(
        db,
        actor,
        room_id=room_id,
        origin_kind="command",
        origin_id=receipt.id,
        ordinal=0,
        frame=0,
        kind=f"message.{state}",
        audience="room",
        message_id=message.id,
        message_version=revision.version,
        request_id=request_id,
        policy_version=policy.version if policy else "body-free",
    )
    if isinstance(command, RoomPost) and people:
        from app.services.room_notifications import notify_mentions

        await notify_mentions(db, actor, event, people)
    access.room.last_activity_at = datetime.now(UTC)
    result: dict[str, object] = {
        "messageId": str(message.id),
        "messageVersion": revision.version,
        "threadId": str(message.thread_id),
    }
    if isinstance(command, RoomPost) and (command.request_agent or command.aggregate_agent_id):
        request = await create_room_request(db, actor, message, access.period_id)
        request.routing_disposition = "open"
        task = RoomTask(
            id=uuid5(request.id, "unassigned"),
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            room_id=room_id,
            request_id=request.id,
        )
        db.add(task)
        await db.flush()
        if command.aggregate_agent_id:
            from app.services.room_collaboration import start_direct_synthesis

            await start_direct_synthesis(
                db, actor, authz, access.room, request, task.id, agents, command.aggregate_agent_id
            )
        result.update(requestId=str(request.id), taskId=str(task.id))
    if isinstance(command, RoomPost) and agents and command.aggregate_agent_id is None:
        request = await admit_room_request(
            db, actor, message_id=message.id, agent_ids=agents, authz=authz, automation=automation
        )
        attempts = (
            await db.scalars(
                select(RoomAssignment.id)
                .where(
                    RoomAssignment.request_id == request.id,
                    RoomAssignment.attempt_no == 1,
                )
                .order_by(RoomAssignment.id)
            )
        ).all()
        if files:
            from app.services.room_file_materials import pin_assignment_files

            for assignment_id in attempts:
                await pin_assignment_files(
                    db,
                    actor,
                    room_id=room_id,
                    assignment_id=assignment_id,
                    file_version_ids=files,
                    authz=authz,
                )
        if automation is not None:
            result["automationKind"] = automation[1].kind
        result.update(requestId=str(request.id), assignmentIds=[str(i) for i in attempts])
    return result
