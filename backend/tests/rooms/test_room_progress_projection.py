"""The original requester can replay only the accepted prefix of its real physical trace."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.authz.room_work_audience import RoomAssignmentSummaryAudience, require_room_work_audience
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.models.organization import Tenant
from app.models.room_journal import RoomEvent
from app.models.room_progress import RoomProgressSource
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_progress_projection import (
    checked_room_progress_text,
    progress_source_digest,
    read_approved_room_progress,
)
from app.services.room_progress_recovery import recover_room_progress
from app.services.room_run_progress_source import RoomRunProgressSource
from app.services.room_timeline_progress import project_room_progress
from app.services.room_timeline_scope import timeline_scope
from app.services.room_timeline_snapshot import snapshot_page, snapshot_response
from app.services.tenants.versioning import bump_timestamp
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution
from tests.rooms.test_room_run_progress_source import _open
from tests.rooms.test_room_run_progress_source import progress_wake as progress_wake
from tests.rooms.test_room_work_audience import add_reader
from tests.rooms.timeline_work_fixture import admit_room_execution_text

_FIRST = "The shared report is ready for review. " * 14
_MORE = "The afternoon meeting will cover the next steps. " * 10


@dataclass(frozen=True)
class Progress:
    rows: ExecutionRows
    bystander: OrgContext
    authz: AuthzService
    policy: GatePolicy
    event: RoomEvent
    marker: RoomProgressSource
    source: RoomRunProgressSource


async def _record(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, *, advance: bool = False
) -> Progress:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr("app.database.async_session", TestSession)
    rows = await seed_unit_room_execution(db)
    bystander = unit_context(OTHER_USER_ID)
    await add_reader(db, rows, bystander)
    authz = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[
            (f"user:{bystander.user_id}", verb, f"room:{rows.room.id}")
            for verb in ("can_view", "can_post", "can_manage_work")
        ],
    )
    await bind_request_authz(authz)
    await admit_room_execution_text(db, rows)
    assert await project_room_statuses(db, rows.actor, rows.room.id) > 0
    await db.commit()
    policy = await read_room_publication_policy(db, rows.actor.tenant_id)
    async with _open(db, policy, rows=rows) as stream:
        await stream.delta(_FIRST)
        source = await stream.read(db)
        assert source is not None and 0 < len(source.body) < len(_FIRST)
        await db.commit()
        marker_id = await recover_room_progress(rows.actor, rows.run.id, stream.fence.generation)
        assert marker_id is not None
        marker = await db.get_one(RoomProgressSource, marker_id)
        event = (
            await db.scalars(
                select(RoomEvent).where(
                    RoomEvent.room_id == rows.room.id,
                    RoomEvent.origin_id == marker.progress_id,
                    RoomEvent.object_version == marker.object_version,
                    RoomEvent.kind == "progress.updated",
                )
            )
        ).one()
        if advance:
            await db.commit()
            await stream.delta(_MORE)
            latest = await stream.read(db)
            assert latest is not None and latest.ordinal > source.ordinal
            assert latest.body.startswith(source.body) and latest.body != source.body
        await db.commit()
    return Progress(rows, bystander, authz, policy, event, marker, source)


async def _read(
    db: AsyncSession,
    data: Progress,
    actor: OrgContext | None = None,
    event: RoomEvent | None = None,
    policy: GatePolicy | None = None,
):
    return await read_approved_room_progress(
        db,
        actor or data.rows.actor,
        data.rows.assignment.id,
        event or data.event,
        policy or data.policy,
        authz=data.authz,
    )


async def test_requester_snapshot_replays_the_marked_prefix_without_worker_identifiers(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = await _record(db, monkeypatch, advance=True)
    rows, event = data.rows, data.event
    allowed = await _read(db, data)
    assert allowed is not None and allowed.body == data.source.body
    assert (allowed.id, allowed.version) == (data.marker.progress_id, 1)
    detail = await timeline_scope(
        db, rows.actor, room_id=rows.room.id, assignment_id=rows.assignment.id, authz=data.authz
    )
    dto = await project_room_progress(db, rows.actor, detail, event)
    assert dto is not None
    assert dto.model_dump(by_alias=True, mode="json") == {
        "v": 1,
        "id": str(allowed.id),
        "assignmentId": str(rows.assignment.id),
        "version": 1,
        "text": data.source.body,
    }
    page, through = await snapshot_page(
        db, rows.actor, detail, event.seq, limit=32, before=None, around=None
    )
    snapshot = snapshot_response(rows.actor, detail, page, through)
    assert snapshot.progress == [dto]
    wire = snapshot.model_dump_json(by_alias=True)
    for private in (
        rows.run.id,
        rows.conversation.id,
        rows.input.id,
        data.marker.id,
        data.marker.trace_id,
    ):
        assert str(private) not in wire
    assert _MORE[:30] not in wire

    reader = data.bystander
    assert (
        await require_room_work_audience(
            db,
            reader,
            rows.room.id,
            RoomAssignmentSummaryAudience(rows.request.id, rows.assignment.id),
            authz=data.authz,
        )
    ).kind == "assignment_summary"
    assert await _read(db, data, reader) is None
    summary = await timeline_scope(db, reader, room_id=rows.room.id, authz=data.authz)
    assert await project_room_progress(db, reader, summary, event) is None


async def test_old_requester_period_never_recovers_its_progress_on_rejoin(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = await _record(db, monkeypatch)
    rows = data.rows
    assert await _read(db, data) is not None
    rows.period.ended_at = datetime.now(UTC)
    await db.commit()
    assert await _read(db, data) is None
    [replacement] = await seed_confirmed_membership(db, rows.actor.user_id, rows.room)
    await db.commit()
    assert replacement.id != data.marker.member_period_id
    assert (
        await require_room_work_audience(
            db,
            rows.actor,
            rows.room.id,
            RoomAssignmentSummaryAudience(rows.request.id, rows.assignment.id),
            authz=data.authz,
        )
    ).member_period_id == replacement.id
    assert await _read(db, data) is None


@pytest.mark.parametrize("change", ["complete", "block"])
async def test_current_hold_or_stricter_policy_suppresses_original_progress(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    data = await _record(db, monkeypatch)
    tenant = await db.get_one(Tenant, data.rows.actor.tenant_id)
    config = ConversationGateConfig(
        web_mode="enforce",
        prohibit_original=True,
        output_hold="complete" if change == "complete" else "progressive",
        on_detection="block" if change == "block" else "redact",
    )
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: config.model_dump(mode="json"),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    latest = await read_room_publication_policy(db, tenant.id)
    assert await checked_room_progress_text(latest, data.source) is None
    assert await _read(db, data, policy=latest) is None
    with pytest.raises(GateRejected) as error:
        await _read(db, data)
    assert error.value.reason == GateReason.STALE_POLICY


async def test_prefix_authentication_binds_every_source_coordinate_and_exact_value(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = await _record(db, monkeypatch)
    marker, source, actor = data.marker, data.source, data.rows.actor

    def proof(
        source: RoomRunProgressSource,
        *,
        run_id: UUID = marker.run_id,
        generation: int = marker.owner_generation,
        actor: OrgContext = actor,
    ) -> str:
        return progress_source_digest(
            actor,
            room_id=marker.room_id,
            assignment_id=marker.assignment_id,
            run_id=run_id,
            owner_generation=generation,
            source=source,
            policy_version=marker.policy_version,
        ).select(marker.digest_version)[1]

    assert (
        marker.digest_version.startswith("tenant-hmac-v1:")
        and proof(source) == marker.prefix_digest
    )
    for digest in [
        proof(replace(source, body=source.body + " ")),
        proof(replace(source, ordinal=source.ordinal + 1)),
        proof(replace(source, frame=source.frame + 1)),
        proof(replace(source, trace_id=uuid4())),
        proof(source, run_id=uuid4()),
        proof(source, generation=marker.owner_generation + 1),
        proof(source, actor=data.bystander),
    ]:
        assert digest != marker.prefix_digest
    fields = {key.name: getattr(data.event, key.name) for key in RoomEvent.__table__.columns}
    for change in (
        {"ordinal": source.ordinal + 1},
        {"frame": source.frame + 1},
        {"origin_id": uuid4()},
        {"object_version": marker.object_version + 1},
        {"assignment_id": uuid4()},
    ):
        assert await _read(db, data, event=RoomEvent(**{**fields, **change})) is None
    disguised = RoomEvent(**{**fields, "recipient_user_id": data.bystander.user_id})
    assert await _read(db, data, data.bystander, disguised) is None
