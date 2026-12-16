from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator

import pytest

from app.marketplace import credential_requirements
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.skill import Skill
from app.services import conversation_run_service
from app.services import tool_connection_wait_open as wait_open
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _postgres_session_factory,
    _seed_conversation,
)

pytestmark = pytest.mark.integration


@pytest.fixture(params=["Asia/Seoul", "America/New_York"])
def process_tz(request: pytest.FixtureRequest) -> Iterator[str]:
    previous = os.environ.get("TZ")
    os.environ["TZ"] = request.param
    time.tzset()
    try:
        yield request.param
    finally:
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()


@pytest.mark.asyncio
async def test_a_skill_key_bound_after_the_run_started_counts_as_a_change(
    process_tz: str,
) -> None:
    sessions, engine = _postgres_session_factory()
    try:
        user_id, agent_id, conversation_id = await _seed_conversation(sessions)
        context = unit_context(user_id)
        async with sessions() as db:
            skill = Skill(
                user_id=user_id,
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
                    }
                ],
            )
            keys = [
                Credential(
                    user_id=user_id,
                    org_id=TEST_ORG_ID,
                    tenant_id=TEST_TENANT_ID,
                    scope="personal",
                    definition_key="http_bearer",
                    name=f"CRM key {index}",
                    data_encrypted="x",
                    key_id="k1",
                    status="active",
                )
                for index in range(2)
            ]
            db.add_all([skill, *keys])
            await db.flush()
            await credential_requirements.upsert_binding(
                db,
                skill=skill,
                context=context,
                requirement_key="crm_login",
                credential_id=keys[0].id,
            )
            await db.commit()

            run = await conversation_run_service.create_run(
                db,
                conversation_id=conversation_id,
                agent_id=agent_id,
                context=context,
                source="chat",
                input_preview="build the CRM report",
            )
            await conversation_run_service.transition_run(
                db, run, "running", worker_instance_id="timezone-lane"
            )
            await db.commit()
            run_id = run.id

        async with sessions() as db:
            run = await db.get_one(ConversationRun, run_id)
            assert run.started_at is not None
            assert not await wait_open.changed_since_start(db, context=context, run=run, items=())

            await credential_requirements.upsert_binding(
                db,
                skill=skill,
                context=context,
                requirement_key="crm_login",
                credential_id=keys[1].id,
            )
            await db.commit()

        async with sessions() as db:
            run = await db.get_one(ConversationRun, run_id)
            assert await wait_open.changed_since_start(db, context=context, run=run, items=())
    finally:
        await engine.dispose()
