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
from app.models import ConversationRun, ConversationRunSteer, IndependentChatJob
from app.schemas.conversation_gate import ConversationGateConfig
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_steers import accept_checked_steer, claim_steers_for_model
from tests.test_chat_steer_routes import enabled as enabled
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversation_inbox import OWNER
from tests.test_independent_chat_jobs import JobRequest
from tests.test_independent_chat_jobs import job_request as job_request
from tests.test_independent_chat_jobs import launch as launch


@pytest.mark.parametrize("suffix", ["", " 자료만 사용해 주세요."])
@pytest.mark.usefixtures("enabled")
async def test_protected_update_is_bound_to_the_original_job_after_parent_finishes(
    client: AsyncClient,
    db: AsyncSession,
    job_request: JobRequest,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
) -> None:
    from langchain_core.messages import HumanMessage

    from app.agent_runtime.chat_steer_model_delivery import steer_message_id
    from app.conversation_gate import runtime_ids
    from app.conversation_gate.model_messages import safe_message
    from app.conversation_gate.policy import current_web_ingress_policy

    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    created = await job_request.create(client)
    parent = await db.get_one(ConversationRun, job_request.run_id)
    child = await db.get_one(ConversationRun, created.child_run_id)
    job = (await db.scalars(select(IndependentChatJob))).one()
    await transition_run(db, parent, "completed")
    await transition_run(db, child, "running", worker_instance_id="job-worker")
    await db.commit()
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    work = WorkAddress(
        parent.conversation_id,
        1,
        1,
        None,
        uuid4(),
        uuid4(),
        1,
        1,
        parent.conversation_id,
        parent.id,
        job.id,
    )
    change = Change("steer", child.conversation_id, uuid4(), run_id=child.id, work=work)

    async def resolve() -> WorkAddress:
        return work

    colliding, safe = UUID(int=22, version=4), UUID(int=13, version=4)
    candidates = iter((colliding, safe))
    monkeypatch.setattr(runtime_ids, "uuid4", lambda: next(candidates))
    for expected in [CheckedChange, Replay]:
        checked = await prepare_change(
            db, OWNER, change, text="job@example.invalid" + suffix, lock_work=resolve
        )
        assert checked is not None and isinstance(checked, expected)
        row = await accept_checked_steer(db, OWNER, checked)
        assert row.source == "parent_instruction" and row.sender_task_id == work.job_id
        assert row.sender_run_id == work.parent_run_id and row.run_id == change.run_id
        assert "[이메일]" + suffix in row.text and "job@example.invalid" not in row.text
        await db.commit()
    assert len((await db.scalars(select(ConversationRunSteer))).all()) == 1
    assert change.run_id
    (received,) = await claim_steers_for_model(
        db, conversation_id=change.conversation_id, run_id=change.run_id
    )
    assert received.id == row.id
    policy = await current_web_ingress_policy(db, OWNER.tenant_id)
    message = HumanMessage(content=received.text, id=steer_message_id(received.id))
    assert (await safe_message(policy, message, direction="ingress")).id == message.id
    assert row.id == safe
