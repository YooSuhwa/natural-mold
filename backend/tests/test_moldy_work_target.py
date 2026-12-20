from uuid import uuid4

import pytest
from sqlalchemy import select

from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.moldy import MoldyContext, MoldyProfile, MoldyStep, MoldyWork
from app.schemas.moldy import MainContext
from app.services.conversation_run_state import transition_run
from app.services.moldy_work_target import resolve_work_target
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_independent_chat_jobs import job_request as job_request
from tests.test_independent_chat_jobs import launch as launch


async def test_work_target_keeps_original_child_after_parent_completion(db, client, job_request):
    job = await job_request.create(client)
    parent = await db.get_one(ConversationRun, job.parent_run_id)
    await transition_run(db, parent, "completed")
    scope = {"user_id": parent.user_id, "tenant_id": parent.tenant_id, "org_id": parent.org_id}
    from app.models.agent import Agent

    managed = await db.get_one(Agent, parent.agent_id)
    managed.is_moldy_managed = True
    await db.flush()
    profile = MoldyProfile(
        **scope, agent_id=parent.agent_id, main_conversation_id=parent.conversation_id
    )
    work = MoldyWork(
        **scope,
        conversation_id=parent.conversation_id,
        main_generation=0,
        execution_mode="delegate",
        operation="delegate.start",
        state="running",
    )
    db.add_all([profile, work])
    await db.flush()
    step = MoldyStep(
        **scope,
        work_id=work.id,
        step_key="research",
        state="running",
        original_run_id=parent.id,
        independent_job_id=job.id,
    )
    db.add_all(
        [
            step,
            MoldyContext(
                **scope,
                profile_id=profile.id,
                execution_conversation_id=parent.conversation_id,
                main_conversation_id=parent.conversation_id,
                main_generation=0,
                context_revision=1,
            ),
        ]
    )
    await db.commit()
    main = MainContext(
        main_conversation_id=parent.conversation_id,
        main_generation=0,
        context_revision=1,
        checkpoint_id=None,
    )
    ctx = unit_context(TEST_USER_ID)
    args = {"main": main, "work_id": work.id, "step_id": step.id, "expected_revision": 1}
    target = await resolve_work_target(db, ctx, **args)
    assert target.run_id == job.child_run_id
    assert target.conversation_id == job.child_conversation_id
    assert target.parent_run_id == job.parent_run_id
    for key, value, status in (("step_id", uuid4(), 404), ("expected_revision", 2, 409)):
        with pytest.raises(AppError) as caught:
            await resolve_work_target(db, ctx, **{**args, key: value})
        assert caught.value.status == status
    step.state = "completed"
    await db.commit()
    with pytest.raises(AppError) as caught:
        await resolve_work_target(db, ctx, **args)
    assert caught.value.status == 409
    assert (await db.scalars(select(MoldyWork))).one().revision == 1
