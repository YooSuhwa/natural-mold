"""A skill's unbound user credential on real PostgreSQL (3-A9, 3-A17, server side).

The queued question launches, and the run's skill credential resolution (the real
``resolve_runtime_credentials``, standing in for the graph preparation) refuses it with
the skill's ``missing`` key requirement. The run's failing transition keeps the
requirement and opens the input's ``retry`` wait (1-5, 2-3). The user then saves the
skill's credential binding over the real route, whose check request (2-5) lets the check
job release the wait and retry the question once; the retried question runs past its
skill.

The route, the queue, the run launch, its failing transition, the check job and the server
submission are real; the queue wake-ups after a release only record their claim.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from app import scheduler_tool_connection_waits as job
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import tenant_encryption
from app.marketplace.skill_runtime import (
    SkillRuntimeDescriptor,
    SkillToolContext,
    resolve_runtime_credentials,
)
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.organization import Tenant
from app.models.skill import AgentSkillLink, Skill
from app.services import ag_ui_server_submission
from app.services import conversation_run_queue_worker as queue_worker
from app.services import tool_connection_wait_worker as worker
from app.services.conversation_run_worker import get_run_task_registry
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.integration.test_conversation_queue_concurrency import _enqueue, _seed_conversation
from tests.integration.test_tool_connection_wait_creation_pg import _Lane

pytestmark = pytest.mark.integration


class _SkillLane(_Lane):
    """The wait lane of ``test_tool_connection_wait_creation_pg`` for an agent whose skill
    needs the caller's CRM login (no tool)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
        super().__init__(monkeypatch)
        self.root = root
        monkeypatch.setattr(settings, "tool_connection_runtime_enabled", True)
        self.resolved: list[str] = []

    async def _executor(self, cfg: Any, payload: Any, **_: Any) -> AsyncGenerator[str, None]:
        self.executed.append(cfg)
        ctx = SkillToolContext(
            cfg.thread_id,
            self.root,
            self.root,
            {
                raw["slug"]: SkillRuntimeDescriptor(
                    uuid.UUID(raw["id"]), raw["slug"], raw["name"], "", self.root, self.root
                )
                for raw in cfg.agent_skills or ()
            },
            tenant_id=cfg.org_context.tenant_id,
        )
        async with self.sessions() as db:
            await resolve_runtime_credentials(ctx, db=db, cfg=cfg)
        self.resolved.append(cfg.thread_id)
        yield ""

    async def seed(self) -> None:
        self.user_id, self.agent_id, self.conversation_id = await _seed_conversation(self.sessions)
        self.context = unit_context(self.user_id)
        async with self.sessions() as db:
            skill = Skill(
                user_id=self.user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                name="CRM 보고서",
                slug=f"crm-report-{uuid.uuid4().hex[:8]}",
                kind="package",
                size_bytes=0,
                credential_requirements=[
                    {
                        "key": "crm_login",
                        "definition_key": "http_bearer",
                        "required": True,
                        "label": "CRM",
                        "fields": ["token"],
                        "injection": "env",
                        "scope": "user",
                        "env_map": {"CRM_TOKEN": "token"},
                    }
                ],
            )
            db.add(skill)
            await db.flush()
            db.add(AgentSkillLink(agent_id=self.agent_id, skill_id=skill.id))
            await db.commit()
            self.skill_id = skill.id

    async def key(self) -> uuid.UUID:
        async with self.sessions() as db:
            credential = Credential(
                user_id=self.user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                scope="personal",
                definition_key="http_bearer",
                name="CRM key",
                data_encrypted="x",
                key_id="k1",
                status="active",
            )
            db.add(credential)
            await db.flush()
            await tenant_encryption.seal(credential, {"token": "crm-secret"}, db=db)
            await db.commit()
            return credential.id

    def launch_on_wake(self) -> list[ConversationRun]:
        """From now on a queue wake-up claims and runs the next input (the real dispatch);
        the list gets each run it finished."""
        finished: list[ConversationRun] = []

        async def wake(conversation_id: uuid.UUID) -> None:
            if conversation_id == self.conversation_id:
                finished.append(await self.launched())

        self.monkeypatch.setattr(worker, "dispatch_next_for_conversation", wake)
        self.monkeypatch.setattr(ag_ui_server_submission, "dispatch_next_for_conversation", wake)
        return finished

    async def launched(self) -> ConversationRun:
        """The real queue dispatch claims the next input and launches its run here; the run
        task is awaited."""
        claimed = await queue_worker.dispatch_next_for_conversation(self.conversation_id)
        assert claimed is not None and claimed.run_id is not None
        task = get_run_task_registry().get(claimed.run_id)
        if task is not None:
            await task
        async with self.sessions() as db:
            return await db.get_one(ConversationRun, claimed.run_id, populate_existing=True)


@pytest.fixture
async def lane(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[_SkillLane]:
    lane = _SkillLane(monkeypatch, tmp_path)
    try:
        await lane.seed()
        yield lane
    finally:
        await lane.engine.dispose()


@pytest.fixture
async def legacy_skill_lane(lane: _SkillLane) -> AsyncIterator[_SkillLane]:
    async with lane.sessions() as db:
        tenant = await db.get_one(Tenant, TEST_TENANT_ID)
        original = tenant.settings
        tenant.settings = {**(original or {}), "skill_intake": {"mode": "off"}}
        await db.commit()
    try:
        yield lane
    finally:
        async with lane.sessions() as db:
            tenant = await db.get_one(Tenant, TEST_TENANT_ID)
            tenant.settings = original
            await db.commit()


@pytest.mark.asyncio
async def test_uninspected_package_cannot_start_a_credential_request(lane: _SkillLane) -> None:
    await _enqueue(
        lane.sessions,
        user_id=lane.user_id,
        conversation_id=lane.conversation_id,
        request_id="crm-unverified",
    )
    run = await lane.launched()
    assert run.status == "failed"
    assert run.error_code == "queue_rehydrate_failed"
    assert not (run.metadata_json or {}).get(requirements.CONNECTION_KEY)
    assert not lane.executed


@pytest.mark.asyncio
async def test_a_skill_key_failure_waits_and_its_binding_save_retries_the_question_once(
    legacy_skill_lane: _SkillLane,
) -> None:
    lane = legacy_skill_lane
    failed_id = await _enqueue(
        lane.sessions,
        user_id=lane.user_id,
        conversation_id=lane.conversation_id,
        request_id="crm-report",
    )

    run = await lane.launched()

    assert (run.status, run.error_code) == ("failed", "MARKETPLACE_CREDENTIAL_REQUIRED")
    [stored] = (run.metadata_json or {})[requirements.CONNECTION_KEY]
    assert stored["resource"] == {"type": "skill", "id": str(lane.skill_id), "name": "CRM 보고서"}
    assert (stored["reason"], stored["fixable_by"], stored["connect"]["kind"]) == (
        "missing",
        "me",
        "api_key",
    )
    [wait] = await lane.waits()
    assert (wait.target_kind, wait.status, wait.input_id, wait.source_run_id) == (
        "retry",
        "verifying",
        failed_id,
        run.id,
    )
    await job.check_due_tool_connection_waits()
    [kept] = await lane.waits()
    assert (kept.status, kept.last_outcome) == ("waiting", "unresolved")

    credential_id = await lane.key()
    async with lane.client() as client:
        response = await client.put(
            f"/api/skills/{lane.skill_id}/credential-bindings/crm_login",
            json={"credential_id": str(credential_id)},
        )

    assert response.status_code == 200, response.text
    [asked] = await lane.waits()
    assert asked.status == "verifying"
    finished = lane.launch_on_wake()
    await job.check_due_tool_connection_waits()
    await job.check_due_tool_connection_waits()
    [done] = await lane.waits()
    assert (done.status, done.continuation) == ("released", "retry_submitted")
    retry_id = done.continuation_input_id
    retries = [row for row in await lane.inputs() if row.id != failed_id]
    assert retry_id is not None and [row.id for row in retries] == [retry_id]
    assert retries[0].client_request_id == f"agui-retry:{failed_id.hex}"
    [retried] = finished
    assert retried.status == "completed"
    assert lane.resolved == [str(lane.conversation_id)]
    assert len(lane.executed) == 2
