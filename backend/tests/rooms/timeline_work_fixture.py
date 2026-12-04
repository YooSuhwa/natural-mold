"""Create a signed Room command revision for the already established work graph."""

from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import (
    RoomTextScope,
    admitted_room_text_digest,
    bind_room_message,
    inspect_room_text,
    read_room_text_policy,
)
from app.models.room_journal import RoomMessageVersion
from app.models.room_work import RoomMessage
from app.schemas.room_message_commands import RoomEdit, RoomPost
from app.services.room_journal import append_event, claim_command, command_digests, finish_command
from tests.rooms.room_execution_fixture import ExecutionRows


async def admit_room_execution_text(
    db: AsyncSession, rows: ExecutionRows, *, version: int = 1
) -> RoomMessageVersion:
    # Worker capability lookup and field inspection use independent sessions.
    await db.commit()
    message = await db.get_one(RoomMessage, rows.request.message_id)
    policy = await read_room_text_policy(db, rows.actor.tenant_id)
    command_id = UUID(message.client_request_id) if version == 1 else uuid4()
    operation = "room_post" if version == 1 else "room_edit"
    text = f"Inspect the shared draft, revision {version}."
    payload: dict[str, object] = {
        "operation": operation,
        "clientRequestId": str(command_id),
        "text": text,
    }
    if version == 1:
        payload["recipientIds"] = [{"kind": "agent", "id": str(rows.agent.id)}]
    else:
        payload.update(messageId=str(message.id), expectedVersion=version - 1)
    command_type = RoomPost if version == 1 else RoomEdit
    payload = command_type.model_validate(payload).model_dump(mode="json", by_alias=True)
    digest = command_digests(
        rows.actor,
        room_id=rows.room.id,
        command_id=command_id,
        operation=operation,
        payload=payload,
        member_period_id=rows.period.id,
    ).select(None)[1]
    source = RoomTextScope(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        room_id=rows.room.id,
        actor_user_id=rows.actor.user_id,
        member_period_id=rows.period.id,
        target_id=message.id,
        thread_id=message.id if version == 1 else message.thread_id,
        operation="post" if version == 1 else "edit",
        target_version=version,
        audience="room",
        command_digest=digest,
        command_id=command_id,
        target_agent_ids=(rows.agent.id,),
    )
    proof = await inspect_room_text(source, policy, text)
    receipt, replay = await claim_command(
        db,
        rows.actor,
        room_id=rows.room.id,
        command_id=command_id,
        operation=operation,
        payload=payload,
        member_period_id=rows.period.id,
    )
    assert not replay and receipt.request_digest == digest
    if version == 1:
        message.thread_id = message.id
        message.body = proof.text
        bind_room_message(message, source, proof)
    revision = RoomMessageVersion(
        tenant_id=source.tenant_id,
        org_id=source.org_id,
        room_id=source.room_id,
        message_id=source.target_id,
        version=version,
        receipt_id=receipt.id,
        state="posted" if version == 1 else "edited",
        body=proof.text,
        body_digest=admitted_room_text_digest(source, proof),
        detector_version=policy.detector_version,
        policy_semantic_digest=room_policy_semantic_digest(policy),
        policy_version=policy.version,
        target_agent_ids=message.target_agent_ids,
    )
    db.add(revision)
    await db.flush()
    message.current_version = version
    if version == 1:
        rows.assignment.input_message_id = message.id
        rows.assignment.input_version = version
        rows.request.input_version = version
    await db.flush()
    await append_event(
        db,
        rows.actor,
        room_id=rows.room.id,
        origin_kind="command",
        origin_id=receipt.id,
        ordinal=0,
        frame=0,
        kind=f"message.{revision.state}",
        audience="room",
        message_id=message.id,
        message_version=version,
        request_id=rows.request.id,
        policy_version=policy.version,
        object_version=version,
    )
    result: dict[str, object] = {
        "messageId": str(message.id),
        "messageVersion": version,
        "threadId": str(message.thread_id),
    }
    if version == 1:
        result.update(requestId=str(rows.request.id), assignmentIds=[str(rows.assignment.id)])
    await finish_command(db, receipt, result)
    return revision
