"""Room metadata, search hits and creation replays use the recipient's current policy."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import get_authz
from app.config import settings
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.migrations.org_authz_v1.contracts import ORG, TENANT
from app.models.organization import Tenant
from app.models.room import Room, RoomInstructionVersion, RoomMemberPeriod
from app.models.room_automation import RoomAutomation
from app.models.room_journal import RoomCommandReceipt
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateConfig,
    DetectionAction,
    GateMode,
)
from app.services import room_automations, room_file_objects
from app.services.tenants.versioning import bump_timestamp
from app.storage.object_store import LocalObjectStore
from tests.authz.d04_support import allow
from tests.conftest import AuthSession
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_work
from tests.rooms.management_api_fixture import ROOMS, member
from tests.rooms.test_room_file_publications import _authorize_client
from tests.rooms.test_room_metadata_commands import _input

__all__ = ["member"]
PRIVATE = "hidden.old@example.invalid"


async def _policy(
    db: AsyncSession,
    mode: GateMode = "enforce",
    action: DetectionAction = "redact",
    *,
    published: bool = True,
    tenant_id: UUID = TENANT,
) -> None:
    tenant = await db.get_one(Tenant, tenant_id)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: published,
        SETTINGS_KEY: ConversationGateConfig(
            web_mode=mode, prohibit_original=mode == "enforce", on_detection=action
        ).model_dump(mode="json"),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()


async def _created_room(
    client: AsyncClient, member: AuthSession, db: AsyncSession
) -> tuple[Room, dict[str, str]]:
    payload = {"request_id": str(uuid4())}
    created = await client.post(ROOMS, json=payload, headers=member.headers())
    assert created.status_code == 201, created.text
    return await db.get_one(Room, UUID(created.json()["id"])), payload


async def test_automation_labels_follow_current_policy_and_revocation_remains_available(
    db: AsyncSession,
) -> None:
    fixture = await make_direct_work(db)
    actor, room_id = fixture.actor, fixture.room.id
    row = RoomAutomation(
        id=uuid4(),
        room_id=room_id,
        org_id=actor.org_id,
        tenant_id=actor.tenant_id,
        user_id=actor.user_id,
        member_period_id=fixture.period.id,
        room_agent_id=uuid4(),
        agent_id=fixture.agents[0].id,
        kind="webhook",
        status="active",
        name=PRIVATE,
        instruction_encrypted="fixture",
        consent_digest="fixture",
        allowed_credential_ids=[],
        max_cost_usd=Decimal("1"),
    )
    db.add(row)
    await db.commit()
    await _policy(db, tenant_id=actor.tenant_id)
    [shown] = await room_automations.list_owned(db, actor, room_id, fixture.authz)
    assert shown.name == "[이메일]"
    await _policy(db, tenant_id=actor.tenant_id, action="block")
    [blocked] = await room_automations.list_owned(db, actor, room_id, fixture.authz)
    assert blocked.name is None
    stopped = await room_automations.stop(db, actor, room_id, row.id, fixture.authz)
    assert stopped.status == "revoked" and stopped.name is None


async def test_empty_room_activity_is_opt_in(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    room, _ = await _created_room(raw_client, member, db)
    for params in ({}, {"activity": "true", "attention": "true"}):
        page = await raw_client.get(ROOMS, params=params)
        assert page.status_code == 200, page.text
        [item] = page.json()["items"]
        assert item["id"] == str(room.id)
        if params:
            assert item["activity"] == {
                "unread": False,
                "badge_count": 0,
                "decisions": 0,
                "running": False,
            }
        else:
            assert "activity" not in item


async def test_room_search_uses_released_names_for_matching_paging_and_pinning(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    await _policy(db)
    ranked: list[str] = []
    stamp = datetime.now(UTC)
    for index, name in enumerate([PRIVATE, "Plan", f"Sales {PRIVATE}", f"Reports {PRIVATE}"]):
        room, _ = await _created_room(raw_client, member, db)
        room.name = name
        room.purpose = "Team" if index == 1 else None
        room.last_activity_at = stamp - timedelta(minutes=index)
        ranked.append(str(room.id))
        await db.commit()
    hidden = await raw_client.get(ROOMS, params={"search": PRIVATE, "limit": 1})
    assert hidden.status_code == 200, hidden.text
    assert hidden.json() == {"items": [], "has_more": False, "pinned": None}

    for offset, item_id, more in [
        (0, ranked[0], True),
        (1, ranked[2], True),
        (2, ranked[3], False),
    ]:
        page = await raw_client.get(
            ROOMS,
            params={
                "search": "[이메일]",
                "offset": offset,
                "limit": 1,
                "include_room_id": ranked[3],
            },
        )
        assert page.status_code == 200, page.text
        assert PRIVATE not in page.text
        result = page.json()
        assert [item["id"] for item in result["items"]] == [item_id]
        assert result["has_more"] is more
        assert result["pinned"]["name"] == "Reports [이메일]"

    await _policy(db, action="block")
    hidden = await raw_client.get(ROOMS, params={"search": "Reports", "include_room_id": ranked[3]})
    assert hidden.status_code == 200, hidden.text
    assert PRIVATE not in hidden.text and "Reports" not in hidden.text
    assert hidden.json()["items"] == [] and hidden.json()["has_more"] is False
    assert hidden.json()["pinned"]["name"] is None


async def test_detail_and_successful_creation_replay_do_not_return_old_text(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    room, payload = await _created_room(raw_client, member, db)
    room.name = PRIVATE
    room.purpose = "Planning"
    await db.commit()
    await _policy(db, action="block")

    detail = await raw_client.get(f"{ROOMS}/{room.id}")
    retry = await raw_client.post(ROOMS, json=payload, headers=member.headers())
    for response in [detail, retry]:
        assert response.status_code == 200, response.text
        assert PRIVATE not in response.text
        output = response.json()
        assert output["name"] is None
        assert output["purpose"] == "Planning"
        assert output["textCommandsAvailable"] is True

    await _policy(db, published=False)
    paused = await raw_client.get(f"{ROOMS}/{room.id}")
    assert paused.status_code == 200, paused.text
    assert paused.json()["textCommandsAvailable"] is False
    assert PRIVATE not in paused.text
    await _policy(db)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    disabled = await raw_client.get(f"{ROOMS}/{room.id}")
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["textCommandsAvailable"] is False
    assert disabled.json()["name"] == "[이메일]"

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    archive = await raw_client.post(f"{ROOMS}/{room.id}/archive", json={}, headers=member.headers())
    assert archive.status_code == 200, archive.text
    archived = await raw_client.get(f"{ROOMS}/{room.id}")
    assert archived.status_code == 200, archived.text
    assert archived.json()["textCommandsAvailable"] is False
    assert archived.json()["name"] == "[이메일]"


@pytest.mark.parametrize("bad_proof", [False, True], ids=["legacy", "incorrect-signature"])
async def test_unapproved_instruction_history_is_withheld(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, bad_proof: bool
) -> None:
    room, _ = await _created_room(raw_client, member, db)
    row = RoomInstructionVersion(
        tenant_id=TENANT,
        org_id=ORG,
        room_id=room.id,
        version=1,
        body="Never released instruction",
        created_by=room.user_id,
    )
    if bad_proof:
        period = await db.scalar(
            select(RoomMemberPeriod.id).where(RoomMemberPeriod.room_id == room.id)
        )
        assert period is not None
        receipt = RoomCommandReceipt(
            room_id=room.id,
            tenant_id=TENANT,
            org_id=ORG,
            actor_user_id=room.user_id,
            member_period_id=period,
            command_id=uuid4(),
            operation="room_instructions",
            digest_version="tenant-hmac-v1:fixture",
            request_digest="4" * 64,
            result={"version": 1},
        )
        db.add(receipt)
        await db.flush()
        policy = await read_room_publication_policy(db, TENANT)
        row.receipt_id = receipt.id
        row.policy_version = policy.version
        row.policy_semantic_digest = room_policy_semantic_digest(policy)
        row.detector_version = policy.detector_version
        row.body_digest = "0" * 64
    db.add(row)
    await db.commit()
    output = await raw_client.get(f"{ROOMS}/{room.id}")
    assert output.status_code == 200, output.text
    assert output.json()["instruction_version"] == 1
    assert output.json()["instructions"] is None
    assert output.json()["instruction_file_version_ids"] == []
    assert row.body not in output.text


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("change", ["policy", "name", "period"])
async def test_detail_rechecks_source_and_membership_after_inspection(
    raw_client: AsyncClient,
    db: AsyncSession,
    member: AuthSession,
    monkeypatch: pytest.MonkeyPatch,
    change: Literal["policy", "name", "period"],
) -> None:
    from app.services import room_metadata_reads

    await _policy(db, mode="observe")
    room, _ = await _created_room(raw_client, member, db)
    room.name = PRIVATE
    await db.commit()
    inspected = asyncio.Event()
    resume = asyncio.Event()
    original = room_metadata_reads.inspect_text

    async def delayed(policy: GatePolicy, text: str, *, direction: Literal["egress"]) -> str:
        result = await original(policy, text, direction=direction)
        if text == PRIVATE:
            inspected.set()
            await asyncio.wait_for(resume.wait(), timeout=5)
        return result

    monkeypatch.setattr(room_metadata_reads, "inspect_text", delayed)
    request = asyncio.create_task(raw_client.get(f"{ROOMS}/{room.id}"))
    try:
        await asyncio.wait_for(inspected.wait(), timeout=5)
        if change == "policy":
            await _policy(db, action="block")
        elif change == "name":
            room.name = "Revised"
            room.metadata_version += 1
            await db.commit()
        else:
            old = (
                await db.scalars(
                    select(RoomMemberPeriod).where(RoomMemberPeriod.room_id == room.id)
                )
            ).one()
            old.ended_at = datetime.now(UTC)
            await db.flush()
            db.add(
                RoomMemberPeriod(
                    tenant_id=TENANT,
                    org_id=ORG,
                    room_id=room.id,
                    user_id=old.user_id,
                    joined_at=old.ended_at,
                )
            )
            await db.commit()
    finally:
        resume.set()
        response = await request
    assert PRIVATE not in response.text
    assert response.status_code in (404, 503), response.text


async def test_off_policy_search_counts_only_displayable_casefolded_matches(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    await _policy(db, mode="off", published=False)
    secret = "api_key=sk-abcdef0123456789abcdef"
    storage_path = "/conversation_history/session_0123456789abcdef0123456789abcdef.md"
    stamp = datetime.now(UTC)
    rooms: list[str] = []
    for index, (name, purpose) in enumerate(
        [
            (f"Straße {secret}", storage_path),
            ("Straße", "Research"),
            ("Design", "STRASSE"),
        ]
    ):
        room, _ = await _created_room(raw_client, member, db)
        room.name = name
        room.purpose = purpose
        room.last_activity_at = stamp - timedelta(minutes=index)
        rooms.append(str(room.id))
        await db.commit()

    for term, offset, expected_ids, more in [
        (secret, 0, [], False),
        ("conversation_history", 0, [], False),
        ("STRASSE", 0, rooms[1:2], True),
        ("straße", 1, rooms[2:], False),
        ("STRASSE", 2, [], False),
    ]:
        page = await raw_client.get(
            ROOMS,
            params={"search": term, "offset": offset, "limit": 1, "include_room_id": rooms[0]},
        )
        assert page.status_code == 200, page.text
        result = page.json()
        assert [item["id"] for item in result["items"]] == expected_ids
        assert result["has_more"] is more
        pinned = result["pinned"]
        assert pinned["id"] == rooms[0]
        assert pinned["name"] is None and pinned["purpose"] is None
        assert secret not in page.text and storage_path not in page.text


async def test_approved_instruction_reports_only_currently_visible_file_versions(
    db: AsyncSession,
    raw_test_app: FastAPI,
    raw_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    scene = await make_direct_work(db, agent_count=0)
    room = str(scene.room.id)
    target = f"room:{room}"
    authz = direct_work_authz(
        scene.room, [], extra=allow(("can_edit_room", target), ("can_revoke", target))
    )
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: authz)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: LocalObjectStore(tmp_path))
    headers = {"X-CSRF-Token": await _authorize_client(raw_client, scene.actor)}
    base = f"{ROOMS}/{room}"
    files: list[str] = []
    for name in ("notes.txt", "table.txt"):
        result = await raw_client.post(
            f"{base}/files",
            content=b"Reviewed material",
            headers={
                **headers,
                "X-Client-Request-Id": str(uuid4()),
                "X-Room-Filename": name,
                "Content-Type": "text/plain",
            },
        )
        assert result.status_code == 201, result.text
        files.append(result.json()["id"])

    command: dict[str, object] = {
        "operation": "room_instructions",
        "clientRequestId": str(uuid4()),
        "expectedVersion": 0,
        "text": f"Send materials to {PRIVATE}",
        "fileVersionIds": files,
    }
    response = await raw_client.post(
        f"{base}/commands", json=_input(room, command), headers=headers
    )
    assert response.status_code == 200, response.text
    assert PRIVATE not in response.text
    visible = await raw_client.get(base)
    assert visible.status_code == 200, visible.text
    assert visible.json()["instructions"] == command["text"]
    assert sorted(visible.json()["instruction_file_version_ids"]) == sorted(files)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    paused = await raw_client.get(base)
    assert paused.status_code == 200, paused.text
    assert paused.json()["textCommandsAvailable"] is False
    assert paused.json()["instructions"] == command["text"]
    assert sorted(paused.json()["instruction_file_version_ids"]) == sorted(files)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)

    withdrawn = await raw_client.delete(
        f"{base}/files/{files[0]}", headers={**headers, "X-Client-Request-Id": str(uuid4())}
    )
    assert withdrawn.status_code == 204, withdrawn.text
    retained = await raw_client.get(base)
    assert retained.status_code == 200, retained.text
    assert retained.json()["instruction_version"] == 1
    assert retained.json()["instructions"] == command["text"]
    assert retained.json()["instruction_file_version_ids"] == files[1:]

    await _policy(db, action="block", tenant_id=scene.actor.tenant_id)
    hidden = await raw_client.get(base)
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()["instructions"] is None
    assert hidden.json()["instruction_file_version_ids"] == []
    assert PRIVATE not in hidden.text and files[1] not in hidden.text

    await _policy(db, mode="off", published=False, tenant_id=scene.actor.tenant_id)
    scene.period.ended_at = datetime.now(UTC)
    await db.commit()
    removed = await raw_client.get(base)
    assert removed.status_code == 404, removed.text
    assert PRIVATE not in removed.text and files[1] not in removed.text
