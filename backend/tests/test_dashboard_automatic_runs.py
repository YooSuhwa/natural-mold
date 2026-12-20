from uuid import UUID, uuid4

import pytest

from app.async_tasks.results import deliver_job_result
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_queue_service import claim_next_input
from app.services.conversation_run_state import transition_run
from tests.authz.agent_route_fixture import seed_agent
from tests.conftest import TEST_USER_ID
from tests.test_async_tasks import OWNER, _end, _inbox, _start
from tests.test_async_tasks import background_work_on as background_work_on
from tests.test_async_tasks import parent as parent
from tests.test_dashboard_analytics import BASE, SCOPE, grant, record

pytestmark = pytest.mark.asyncio


async def test_automatic_result_after_parent_completion_is_not_a_web_turn(
    db, client, parent, background_work_on
):
    job = await _start(db, parent)
    await _end(db, parent.run_id)
    await _end(db, job.child_run_id)
    for _ in range(2):
        await deliver_job_result(job.id, OWNER)
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert len(inputs) == 1 and not steers
    background_work_on.assert_awaited_once_with(parent.scope.conversation_id)
    claimed = await claim_next_input(
        db, context=OWNER, conversation_id=parent.scope.conversation_id
    )
    assert claimed is not None
    await transition_run(db, claimed.run, "running", worker_instance_id="result-worker")
    await transition_run(db, claimed.run, "completed")
    await grant(db, role="admin")
    await deliver_job_result(job.id, OWNER)
    path = f"{BASE}/agents/{job.parent_agent_id}"
    assert (await client.get(path + "/performance?scope=self")).json()["started"] == 1
    assert (await client.get(path + "/runs?scope=self")).json()["total"] == 1
    assert (await client.get(BASE + "/overview")).json()["started"] == 1
    child = await client.get(f"{BASE}/agents/{job.child_agent_id}/performance")
    assert child.json()["started"] == 0


async def test_automatic_origins_and_their_resumes_are_excluded_from_web_costs(db, client):
    agent = UUID(await seed_agent(owner=TEST_USER_ID))

    def resume(previous, status, metadata=None):
        attempt = ConversationRun(
            id=uuid4(),
            agent_id=agent,
            user_id=TEST_USER_ID,
            conversation_id=previous.conversation_id,
            parent_run_id=previous.id,
            source="resume",
            started_at=previous.started_at,
            status=status,
            run_source="CHAT",
            invoker_type="user",
            metadata_json=metadata,
            **SCOPE,
        )
        db.add(attempt)
        return attempt

    original = await record(db, agent, status="interrupted", tokens=3, cost="0.03", linked=True)
    resume(resume(original, "interrupted"), "completed")
    resume(original, "completed", {"team_reply_resume": {"question": str(uuid4())}})
    for metadata in (
        {"inbox_source": "subagent_result"},
        {"inbox_source": "conversation_message"},
        {"inbox_source": "conversation_reply"},
        {"inbox_source": "parent_instruction"},
        {"goal_followup_input_id": str(uuid4())},
    ):
        run = await record(
            db,
            agent,
            status="interrupted",
            tokens=21,
            cost="0.21",
            linked=True,
        )
        run.metadata_json = metadata
        resume(resume(run, "interrupted"), "completed")
    await grant(db, role="admin")
    path = f"{BASE}/agents/{agent}"
    performance = (await client.get(path + "/performance")).json()
    assert performance["started"] == 3 and performance["settled"]["tokens"] == 3
    assert (await client.get(path + "/runs?scope=self")).json()["total"] == 3
    (row,) = (await client.get(BASE + "/agents")).json()["items"]
    assert row["started"] == 3 and row["cost"] == performance["settled"]["amount"]
