"""A weekly-only policy stops background memory jobs and workflow editing before inference."""

from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ConflictError
from app.jobs.context import JobContext
from app.models.organization import OrganizationMember
from app.models.token_usage import TokenUsage
from app.services import memory_consolidation, memory_trigger_memo
from app.tenancy import limits
from tests.authz.h03_support import ME, TEST_ORG_ID, TEST_TENANT_ID
from tests.authz.unit_scope_fixture import ensure_unit_scope
from tests.conftest import TestSession
from tests.test_memory_trigger_memo import _seed
from tests.test_workflow_ai_edit import _assist, _create


@pytest.mark.asyncio
async def test_weekly_policy_blocks_all_three_auxiliary_model_calls(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = await _seed(db)
    await ensure_unit_scope(db, ME)
    member = await db.get_one(OrganizationMember, (TEST_ORG_ID, ME.id))
    member.weekly_spend_limit = Decimal(0)
    await db.commit()
    limits.reset_cache()
    model = AsyncMock()
    monkeypatch.setattr(memory_consolidation, "system_model_call", model)

    for handler, kind, payload in [
        (
            memory_consolidation._run_job,
            memory_consolidation.CONSOLIDATE_JOB,
            {"org_id": str(TEST_ORG_ID), "user_id": str(ME.id)},
        ),
        (
            memory_trigger_memo._run_job,
            memory_trigger_memo.TRIGGER_MEMO_JOB,
            {"trigger_id": str(seeded["trigger"].id), "run_id": str(seeded["run"].id)},
        ),
    ]:
        job = JobContext(
            job_id=uuid4(),
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            actor_id=ME.id,
            type=kind,
            attempt=1,
            payload=payload,
            session=TestSession,
            _progress=AsyncMock(),
        )
        assert await handler(job) == {"outcome": "skipped", "reason": "usage_limit"}
    with pytest.raises(ConflictError) as refused:
        await _assist(db, await _create(client), "단계를 추가해 주세요")
    assert (refused.value.code, refused.value.status) == ("QUOTA_EXCEEDED", 409)
    model.assert_not_awaited()
    assert await db.scalar(select(TokenUsage.id)) is None
    limits.reset_cache()
