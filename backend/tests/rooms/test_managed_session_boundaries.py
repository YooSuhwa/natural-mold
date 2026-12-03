"""An existing Room assignment never becomes a builder session or a deployment-key thread."""

from uuid import UUID, uuid4

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import service as api_service
from app.auth.jwt import create_csrf_token
from app.config import settings
from app.models.agent_api import AgentApiRun, AgentApiThread
from app.models.builder_session import BuilderSession
from app.models.skill_builder_session import SkillBuilderSession
from app.schemas.agent_api import AgentApiKeyCreate, AgentDeploymentCreate
from app.services import skill_builder_service
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.test_ag_ui_v1_read_recovery import _sign_in


async def test_builders_verify_their_bound_conversation(
    raw_client: AsyncClient, db: AsyncSession
) -> None:
    rows = await seed_unit_room_execution(db)
    skill = await skill_builder_service.create_session(db, context=rows.actor, user_request="Skill")
    await db.commit()
    _sign_in(raw_client)
    csrf = create_csrf_token(rows.actor.user_id)
    raw_client.cookies.set(settings.cookie_name_csrf, csrf)
    raw_client.headers["X-CSRF-Token"] = csrf
    started = await raw_client.post(
        "/api/builder",
        json={"user_request": "Create an agent", "client_request_id": str(uuid4())},
    )
    assert started.status_code == 201, started.text
    session_id = started.json()["id"]
    builder_url = f"/api/builder/{session_id}"
    bound = await raw_client.put(f"{builder_url}/conversation")
    assert bound.status_code == 200 and bound.json()["conversation_id"] == session_id
    skill_url = f"/api/skill-builder/{skill.id}"
    assert (await raw_client.get(skill_url)).status_code == 200

    builder = await db.get(BuilderSession, UUID(session_id))
    assert builder is not None
    builder.conversation_id = rows.conversation.id
    skill.conversation_id = rows.conversation.id
    await db.commit()

    assert (await raw_client.get(builder_url)).status_code == 404
    assert (await raw_client.put(f"{builder_url}/conversation")).status_code == 404
    assert (await raw_client.get(skill_url)).status_code == 404
    listed = await raw_client.get("/api/skill-builder")
    assert listed.status_code == 200 and listed.json() == []
    assert await db.scalar(select(SkillBuilderSession.conversation_id)) == rows.conversation.id


async def test_deployment_key_cannot_read_a_room_via_its_api_thread_or_run(
    raw_client: AsyncClient, db: AsyncSession
) -> None:
    rows = await seed_unit_room_execution(db)
    deployment = await api_service.create_deployment(
        db, rows.actor, AgentDeploymentCreate(agent_id=rows.agent.id)
    )
    key, value = await api_service.create_api_key(
        db,
        rows.actor,
        AgentApiKeyCreate(
            name="Fixture", deployment_ids=[deployment.id], scopes=["invoke", "read"]
        ),
    )
    headers = {"Authorization": f"Bearer {value}"}
    created = await raw_client.post(
        "/v1/threads", headers=headers, json={"agent_id": deployment.public_id}
    )
    assert created.status_code == 201, created.text
    thread = await db.scalar(
        select(AgentApiThread).where(AgentApiThread.public_id == created.json()["id"])
    )
    assert thread is not None
    thread_url = f"/v1/threads/{thread.public_id}"
    assert (await raw_client.get(thread_url, headers=headers)).status_code == 200
    assert (
        await raw_client.get(f"/v1/threads/{rows.conversation.id}", headers=headers)
    ).status_code == 404
    dify = await raw_client.post(
        f"/v1/agents/{deployment.public_id}/chat-messages",
        headers=headers,
        json={"query": "Continue", "conversation_id": str(rows.conversation.id)},
    )
    assert dify.status_code == 404, dify.text
    run = AgentApiRun(
        public_id=f"run_{uuid4().hex}",
        user_id=rows.actor.user_id,
        tenant_id=rows.actor.tenant_id,
        deployment_id=deployment.id,
        deployment_public_id_snapshot=deployment.public_id,
        api_key_id=key.id,
        thread_id=thread.id,
        conversation_id=thread.conversation_id,
        mode="wait",
        status="succeeded",
        output={"answer": "Synthetic response"},
    )
    db.add(run)
    await db.commit()
    run_url = f"/v1/runs/{run.public_id}"
    visible = await raw_client.get(run_url, headers=headers)
    assert visible.status_code == 200 and visible.json()["output"] == run.output

    # A stale physical run reference by itself must not make a Room run readable or claimable.
    run.conversation_run_id = rows.run.id
    await db.commit()
    assert (await raw_client.get(run_url, headers=headers)).status_code == 404
    run.conversation_run_id = None
    thread.conversation_id = rows.conversation.id
    await db.commit()
    assert (await raw_client.get(run_url, headers=headers)).status_code == 404
    run.conversation_id = rows.conversation.id
    await db.commit()
    assert (await raw_client.get(run_url, headers=headers)).status_code == 404
    assert (await raw_client.get(thread_url, headers=headers)).status_code == 404
    wait = await raw_client.post(
        f"{thread_url}/runs/wait",
        headers=headers,
        json={
            "agent_id": deployment.public_id,
            "input": {"messages": [{"role": "user", "content": "Hello"}]},
        },
    )
    assert wait.status_code == 404, wait.text
    assert await db.scalar(select(func.count()).select_from(AgentApiRun)) == 1
