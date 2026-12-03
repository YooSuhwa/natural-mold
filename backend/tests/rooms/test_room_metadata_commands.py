"""Protected room setting edits use the same atomic receipt as timeline writes."""

import json
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.migrations.org_authz_v1.contracts import TENANT
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.room import Room, RoomInstructionVersion
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.schemas.room_metadata_commands import RoomInstructionsCommand
from app.services import room_journal, room_metadata
from app.services.tenants.versioning import bump_timestamp
from tests.authz.d04_support import allow
from tests.conftest import AuthSession
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_work
from tests.rooms.management_api_fixture import ROOMS, member, room_events

__all__ = ["member"]


def _input(room: str, command: dict[str, object]) -> dict[str, object]:
    return {
        "threadId": room,
        "runId": f"mctl1:{command['operation']}:{command['clientRequestId']}",
        "protocolVersion": "1.0",
        "messages": [],
        "tools": [],
        "context": [],
        "state": {},
        "forwardedProps": {"moldy": command},
    }


def _result(response: Response) -> dict[str, object]:
    assert response.status_code == 200, response.text
    frames = [
        json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")
    ]
    assert [event["type"] for event in frames] == ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]
    assert frames[1]["name"] == "moldy.command_receipt"
    return frames[1]["value"]


async def test_policy_republication_between_inspection_and_settings_commit_leaves_no_effect(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    fixture = await make_direct_work(db, agent_count=0)
    actor, room_id, period = fixture.actor, fixture.room.id, fixture.period.id
    authz = direct_work_authz(fixture.room, [], extra=allow(("can_edit_room", f"room:{room_id}")))
    await bind_request_authz(authz)
    command = RoomInstructionsCommand.model_validate(
        {
            "clientRequestId": str(uuid4()),
            "operation": "room_instructions",
            "expectedVersion": 0,
            "text": "Summarize approved notes",
        }
    )
    payload = command.model_dump(mode="json", by_alias=True)
    digest = room_journal.command_digests(
        actor,
        room_id=room_id,
        command_id=command.client_request_id,
        operation=command.operation,
        payload=payload,
        member_period_id=period,
    ).select(None)[1]
    prepared = await room_metadata.prepare_room_metadata(
        db,
        actor,
        authz,
        room_id,
        command,
        command_digest=digest,
    )
    assert not db.in_transaction()
    tenant = await db.get_one(Tenant, actor.tenant_id)
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    receipt, replay = await room_journal.claim_command(
        db,
        actor,
        room_id=room_id,
        command_id=command.client_request_id,
        operation=command.operation,
        payload=payload,
        member_period_id=period,
    )
    assert not replay
    with pytest.raises(GateRejected) as caught:
        await room_metadata.apply_room_metadata(
            db, actor, authz, room_id, command, prepared, receipt
        )
    assert caught.value.reason == GateReason.STALE_POLICY
    await db.rollback()
    for table in (RoomCommandReceipt, RoomEvent, RoomInstructionVersion):
        assert await db.scalar(select(func.count()).select_from(table)) == 0


async def test_settings_share_a_metadata_revision_but_pin_instructions_independently(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    tenant = await db.get_one(Tenant, TENANT)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce", prohibit_original=True).model_dump(
            mode="json"
        ),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    created = await raw_client.post(ROOMS, json={}, headers=member.headers())
    assert created.status_code == 201, created.text
    room = created.json()["id"]
    endpoint = f"{ROOMS}/{room}/commands"
    secret = "synthetic-private@example.invalid"

    async def send(command: dict[str, object]) -> Response:
        return await raw_client.post(endpoint, json=_input(room, command), headers=member.headers())

    name = {
        "operation": "room_metadata",
        "field": "name",
        "text": f"Contact {secret}",
        "expectedVersion": 0,
        "clientRequestId": str(uuid4()),
    }
    accepted = _result(await send(name))
    assert accepted["version"] == 1 and secret not in str(accepted)
    assert _result(await send(name)) == accepted
    assert (await send({**name, "text": "Other name"})).status_code == 409
    purpose = {**name, "clientRequestId": str(uuid4()), "field": "purpose", "text": "Meeting notes"}
    assert (await send(purpose)).status_code == 409
    assert _result(await send({**purpose, "expectedVersion": 1}))["version"] == 2

    instruction = {
        "operation": "room_instructions",
        "expectedVersion": 0,
        "clientRequestId": str(uuid4()),
        "text": f"Send summaries to {secret}",
    }
    admitted = _result(await send(instruction))
    assert admitted["version"] == 1 and secret not in str(admitted)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    assert _result(await send(instruction)) == admitted
    assert (
        await send({**instruction, "clientRequestId": str(uuid4()), "expectedVersion": 1})
    ).status_code == 503

    db.expire_all()
    persisted = await db.get_one(Room, UUID(room))
    version = (await db.scalars(select(RoomInstructionVersion))).one()
    assert persisted.metadata_version == 2 and persisted.name and secret not in persisted.name
    assert persisted.purpose == "Meeting notes"
    assert version.version == 1 and secret not in version.body and version.receipt_id
    assert version.body_digest and version.policy_semantic_digest
    assert await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) == 3
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 0
    assert [row.kind for row in await db.scalars(select(RoomEvent).order_by(RoomEvent.seq))] == [
        "room.metadata",
        "room.metadata",
        "room.instructions",
    ]
    assert [(event.action, event.event_metadata) for event in (await room_events(db))[1:]] == [
        ("room.update", {"field": "name", "version": 1}),
        ("room.update", {"field": "purpose", "version": 2}),
        ("room.instructions_update", {"field": "instructions", "version": 1}),
    ]
