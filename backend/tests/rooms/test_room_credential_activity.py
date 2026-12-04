"""A shared credential's editor sees its ordinary use without seeing a private Room run."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.skill_executor_audit import record_credential_audits
from app.marketplace.skill_runtime import (
    ResolvedCredential,
    SkillRuntimeDescriptor,
    SkillToolContext,
)
from app.models.conversation import Conversation
from app.models.credential_audit_log import CredentialAuditLog
from tests.authz.e01_support import OTHER_USER_ID, add_credential
from tests.authz.e09_support import acting_as
from tests.authz.h03_support import ME, OTHER
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import seed_unit_room_execution


async def test_skill_use_of_fixed_credential_keeps_physical_ids_off_both_activity_lists(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)
    rows = await seed_unit_room_execution(db, agent_owner_id=OTHER_USER_ID)
    credential = await add_credential(db, owner=OTHER_USER_ID)
    personal = Conversation(
        agent_id=rows.agent.id,
        agent_name_snapshot=rows.agent.name,
        user_id=OTHER_USER_ID,
        org_id=rows.actor.org_id,
        tenant_id=rows.actor.tenant_id,
        last_activity_at=datetime.now(UTC),
    )
    db.add(personal)
    await db.commit()

    resolved = ResolvedCredential(credential.id, credential.definition_key, {}, {})
    descriptor = SkillRuntimeDescriptor(uuid4(), "clock", "Clock", "", tmp_path, tmp_path)
    for thread, actor, run in (
        (personal.id, OTHER.id, None),
        (rows.conversation.id, rows.actor.user_id, str(rows.run.id)),
    ):
        ctx = SkillToolContext(
            thread_id=str(thread),
            tenant_id=rows.actor.tenant_id,
            user_id=actor,
            agent_id=rows.agent.id,
            run_id=run,
            runtime_root=tmp_path,
            output_dir=tmp_path,
        )
        await record_credential_audits(
            ctx,
            descriptor,
            injected_credentials=[("http", resolved)],
            executable="python",
            timeout_seconds=5,
        )
    records = (
        await db.scalars(
            select(CredentialAuditLog).where(CredentialAuditLog.credential_id == credential.id)
        )
    ).all()
    assert {(log.source, log.log_metadata["thread_id"]) for log in records if log.log_metadata} == {
        ("runtime", str(personal.id)),
        ("room_execution", str(rows.conversation.id)),
    }
    with acting_as(test_app, OTHER, rows.actor.org_id):
        credential_page = await client.get(
            f"/api/credentials/{credential.id}/audit-logs", params={"limit": 1}
        )
        assert credential_page.status_code == 200, credential_page.text
        [visible] = credential_page.json()
        assert visible["source"] == "runtime" and visible["log_metadata"]["thread_id"] == str(
            personal.id
        )
    for user, expected in ((ME, []), (OTHER, [str(personal.id)])):
        with acting_as(test_app, user, rows.actor.org_id):
            page = await client.get(
                "/api/audit-events", params={"scope": "mine", "action": "credential.invoke"}
            )
        assert page.status_code == 200
        assert [item["metadata"]["thread_id"] for item in page.json()["items"]] == expected
