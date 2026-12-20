from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.web_changes import (
    Change,
    CheckedChange,
    Replay,
    WorkAddress,
    prepare_change,
)
from app.exceptions import AppError
from app.models import ConversationRun, ConversationRunSteer, IndependentChatJob
from app.models.moldy import MoldyStep, MoldyWork
from app.schemas.conversation_gate import ConversationGateConfig
from app.schemas.moldy import MainContext
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_steers import accept_checked_steer, claim_steers_for_model
from app.services.moldy_work_target import WorkTarget, resolve_work_target
from tests.test_chat_steer_routes import enabled as enabled
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversation_inbox import OWNER
from tests.test_dashboard_analytics import grant
from tests.test_moldy_analytics_inputs import effects, overview
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured


@pytest.mark.usefixtures("enabled")
@pytest.mark.parametrize("policy_changed", [False, True])
async def test_task_replay_redacts_once_after_main_ends(
    client: AsyncClient,
    db: AsyncSession,
    main_run: dict[str, object],
    policy_changed: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    await grant(db, role="admin")
    if not policy_changed:
        await _publish_policy(
            db, ConversationGateConfig(web_mode="enforce", prohibit_original=True)
        )
    before = await effects(db)
    result = await client.post(WORK, json=main_run)
    assert result.status_code == 201
    assert (await client.post(WORK, json=main_run)).json() == result.json()
    launch.assert_awaited_once()
    job = (await db.scalars(select(IndependentChatJob))).one()
    step = (await db.scalars(select(MoldyStep))).one()
    work = (await db.scalars(select(MoldyWork))).one()
    assert step.independent_job_id == job.id and work.id == UUID(result.json()["work_id"])
    assert job.child_run_id
    parent = await db.get_one(ConversationRun, job.parent_run_id)
    child = await db.get_one(ConversationRun, job.child_run_id)
    assert parent.status == "completed"
    await transition_run(db, child, "running", worker_instance_id="job-worker")
    await db.commit()
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    main = MainContext.model_validate(main_run["main"])
    wid, sid, expected = work.id, step.id, work.revision
    assert await overview(client) == 0

    async def resolve(inspected: WorkTarget | None = None) -> WorkTarget:
        return await resolve_work_target(
            db,
            OWNER,
            main=main,
            work_id=wid,
            step_id=sid,
            expected_revision=expected,
            inspected=inspected,
        )

    def address(target: WorkTarget) -> WorkAddress:
        return WorkAddress(
            main.main_conversation_id,
            main.main_generation,
            main.context_revision,
            main.checkpoint_id,
            target.work_id,
            target.step_id,
            target.revision,
            target.instruction_revision,
            target.parent_conversation_id,
            target.parent_run_id,
            target.job_id,
        )

    original = await resolve()
    assert original.run_id == child.id and original.job_id == job.id
    change = Change(
        "steer", original.conversation_id, uuid4(), run_id=original.run_id, work=address(original)
    )

    async def verify() -> WorkAddress:
        return address(await resolve(original))

    if policy_changed:
        prior = await effects(db)
        with pytest.raises(AppError) as denial:
            await prepare_change(
                db, OWNER, change, text="work-check@example.invalid", lock_work=verify
            )
        assert denial.value.status == 404
        await db.rollback()
        assert await effects(db) == prior
        original_run = await db.get_one(ConversationRun, original.run_id)
        assert original_run.status == "running" and original_run.cancel_requested_at is None
        assert await overview(client) == 0
        return

    for kind in (CheckedChange, Replay):
        checked = await prepare_change(
            db, OWNER, change, text="work-check@example.invalid", lock_work=verify
        )
        assert checked is not None and isinstance(checked, kind)
        row = await accept_checked_steer(db, OWNER, checked)
        assert row.sender_task_id == original.job_id and row.source == "parent_instruction"
        assert row.run_id == original.run_id and row.sender_run_id == original.parent_run_id
        assert "[이메일]" in row.text and "work-check@example.invalid" not in row.text
        await db.commit()

    (steer,) = (await db.scalars(select(ConversationRunSteer))).all()
    (staged,) = await claim_steers_for_model(
        db, conversation_id=original.conversation_id, run_id=original.run_id
    )
    assert steer.id == staged.id
    await db.commit()
    for path in [WORK, f"{WORK}/{wid}"]:
        view = await client.get(path)
        assert view.status_code == 200
        assert "work-check@example.invalid" not in view.text
    assert await overview(client) == 0
    after = await effects(db)
    assert after["conversation_runs"] == before["conversation_runs"] + 1
    assert after["web_change_receipts"] == before["web_change_receipts"] + 1
    assert (
        after["spend_events"] == before["spend_events"]
        and after["token_usages"] == before["token_usages"]
    )
