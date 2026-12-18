from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.credentials.creation import CredentialCreation
from app.marketplace.skill_runtime import (
    ResolvedCredential,
    SkillRuntimeDescriptor,
    SkillToolContext,
)
from app.models.audit_event import AuditEvent
from app.models.credential_audit_log import CredentialAuditLog
from app.models.skill import Skill
from app.models.skill_usage_event import SkillUsageEvent
from app.models.user import User
from tests.authz.unit_scope_fixture import create_test_credential, unit_context
from tests.conftest import TEST_USER_ID, TestSession, seed_agent

pytestmark = pytest.mark.asyncio


async def test_execute_in_skill_records_credential_audit_without_secret_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)
    monkeypatch.setattr("app.services.skill_usage_service.async_session", TestSession)
    async with TestSession() as db:
        _, _, agent = await seed_agent(db)
        scope = unit_context(TEST_USER_ID)
        skill = Skill(
            user_id=TEST_USER_ID,
            tenant_id=scope.tenant_id,
            org_id=scope.org_id,
            slug="audited",
            name="Audited",
            kind="package",
        )
        db.add(skill)
        credential = await create_test_credential(
            db,
            CredentialCreation(
                definition_key="openai", name="skill key", data={"api_key": "sk-runtime-secret"}
            ),
            scope,
        )
        _, _, agent = await seed_agent(db)
        scope = unit_context(TEST_USER_ID)
        skill = Skill(
            user_id=TEST_USER_ID,
            org_id=scope.org_id,
            tenant_id=scope.tenant_id,
            name="Audited",
            slug="audited",
            kind="package",
        )
        db.add(skill)
        await db.commit()
        credential_id = credential.id

    runtime_root = tmp_path / "runtime"
    skill_dir = runtime_root / "audited"
    scripts_dir = skill_dir / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "echo.py").write_text("import os\nprint(os.environ.get('OPENAI_API_KEY'))\n")
    agent_id = agent.id
    run_id = str(uuid.uuid4())
    descriptor = SkillRuntimeDescriptor(
        id=skill.id,
        slug="audited",
        name="Audited",
        description="uses a credential",
        original_storage_path=skill_dir,
        runtime_storage_path=skill_dir,
        credential_bindings={
            "openai": ResolvedCredential(
                credential_id=credential_id,
                definition_key="openai",
                env_map={"api_key": "OPENAI_API_KEY"},
                decrypted={"api_key": "sk-runtime-secret"},
            )
        },
    )
    ctx = SkillToolContext(
        thread_id="thread-audit",
        tenant_id=scope.tenant_id,
        output_dir=tmp_path / "outputs",
        runtime_root=runtime_root,
        descriptors={"audited": descriptor},
        user_id=TEST_USER_ID,
        agent_id=agent_id,
        run_id=run_id,
    )
    tool = _create_skill_execute_tool(ctx)

    result = await tool.ainvoke(
        {
            "skill_directory": "/runtime/thread-audit/skills/audited/",
            "command": "python scripts/echo.py",
        }
    )

    async with TestSession() as db:
        usage = (await db.scalars(select(SkillUsageEvent).filter_by(skill_id=descriptor.id))).one()
        rows = (
            (
                await db.execute(
                    select(CredentialAuditLog).where(CredentialAuditLog.action == "invoke")
                )
            )
            .scalars()
            .all()
        )

        usage = (
            await db.scalars(
                select(SkillUsageEvent).filter_by(
                    skill_id=descriptor.id, user_id=TEST_USER_ID, source_kind="chat_execution"
                )
            )
        ).one()

    assert usage.execution_count == 1
    assert usage.agent_id == agent_id
    assert "sk-runtime-secret" not in result
    assert usage.source_kind == "chat_execution"
    assert usage.user_id == TEST_USER_ID
    assert usage.agent_id == agent_id
    assert usage.execution_count == 1
    assert len(rows) == 1
    row = rows[0]
    assert row.credential_id == credential_id
    assert row.actor_user_id == TEST_USER_ID
    assert row.source == "runtime"
    assert row.log_metadata is not None
    assert row.log_metadata == {
        "kind": "execute_in_skill",
        "skill_id": str(descriptor.id),
        "skill_slug": "audited",
        "requirement_key": "openai",
        "thread_id": "thread-audit",
        "command_executable": Path(sys.executable).name,
        "timeout_seconds": 30.0,
        "agent_id": str(agent_id),
        "run_id": run_id,
    }
    metadata_text = str(row.log_metadata)
    assert "sk-runtime-secret" not in metadata_text
    assert "scripts/echo.py" not in metadata_text


async def test_execute_in_skill_blocks_undeclared_network_and_audits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)
    async with TestSession() as db:
        db.add(User(id=TEST_USER_ID, email="skill-network@test", name="Skill Network"))
        await db.commit()

    runtime_root = tmp_path / "runtime"
    skill_dir = runtime_root / "networked"
    skill_dir.mkdir(parents=True)
    descriptor = SkillRuntimeDescriptor(
        id=uuid.uuid4(),
        slug="networked",
        name="Networked",
        description="tries curl",
        original_storage_path=skill_dir,
        runtime_storage_path=skill_dir,
    )
    ctx = SkillToolContext(
        thread_id="thread-network",
        tenant_id=uuid.uuid4(),
        output_dir=tmp_path / "outputs",
        runtime_root=runtime_root,
        descriptors={"networked": descriptor},
        user_id=TEST_USER_ID,
        run_id="eval-run-1",
    )
    tool = _create_skill_execute_tool(ctx)

    result = await tool.ainvoke(
        {
            "skill_directory": "/runtime/thread-network/skills/networked/",
            "command": "curl https://example.com/private?token=raw",
        }
    )

    async with TestSession() as db:
        event = (
            await db.execute(
                select(AuditEvent).where(AuditEvent.action == "skill_security.sandbox_denied")
            )
        ).scalar_one()

    assert "requires execution_profile.requires_network=true" in result
    assert event.outcome == "denied"
    assert event.reason_code == "undeclared_network"
    assert event.run_id == "eval-run-1"
    assert event.event_metadata == {
        "kind": "execute_in_skill",
        "skill_id": str(descriptor.id),
        "skill_slug": "networked",
        "thread_id": "thread-network",
        "command_executable": "curl",
    }
    assert "example.com" not in str(event.event_metadata)
    assert "raw" not in str(event.event_metadata)
