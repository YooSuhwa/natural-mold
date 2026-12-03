"""A transport job is private to the Room even when the viewer requested the run."""

import asyncio
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.jwt import create_csrf_token
from app.config import settings
from app.conversation_runs.site import CHAT_JOBS, ROOM_JOBS, RUN_JOB
from app.jobs import service
from app.models.conversation import Conversation
from app.services import conversation_run_service
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.test_ag_ui_v1_read_recovery import _sign_in


@pytest.mark.parametrize("job_type", CHAT_JOBS)
async def test_personal_job_http_requires_a_personal_run(
    db: AsyncSession, raw_client: AsyncClient, job_type: str
) -> None:
    rows = await seed_unit_room_execution(db)
    room_run_id = str(rows.run.id)
    hidden = await service.enqueue(
        db,
        rows.actor,
        service.EnqueueRequest(
            job_type,
            {"run_id": room_run_id, "input_id": str(rows.input.id)},
            resource_id=room_run_id,
            idempotency_key=room_run_id,
        ),
        actor_id=rows.actor.user_id,
    )
    hidden.progress_note = "Room progress"
    await db.commit()

    cid = await seed_conversation_with_agent()
    conversation = await db.get(Conversation, cid)
    assert conversation is not None and conversation.agent_id is not None
    run = await conversation_run_service.create_run(
        db,
        conversation_id=cid,
        context=rows.actor,
        agent_id=conversation.agent_id,
        source="chat",
        input_preview=None,
    )
    private_run_id = str(run.id)
    personal = await service.enqueue(
        db,
        rows.actor,
        service.EnqueueRequest(
            RUN_JOB if job_type in ROOM_JOBS else job_type,
            {"run_id": private_run_id},
            resource_id=private_run_id,
            idempotency_key=private_run_id,
        ),
        actor_id=rows.actor.user_id,
    )
    personal.state = "succeeded"
    await db.commit()

    _sign_in(raw_client)
    csrf = create_csrf_token(TEST_USER_ID)
    raw_client.cookies.set(settings.cookie_name_csrf, csrf)
    raw_client.headers["X-CSRF-Token"] = csrf
    personal_url = f"/api/jobs/{personal.id}"
    assert (await raw_client.get(personal_url)).json()["resource_id"] == private_run_id
    stream = await raw_client.get(personal_url + "/events")
    assert stream.status_code == 200 and private_run_id in stream.text
    assert (await raw_client.post(personal_url + "/cancel")).status_code == 409

    hidden_url = f"/api/jobs/{hidden.id}"
    missing_url = f"/api/jobs/{uuid4()}"
    for method, suffix in (("GET", ""), ("GET", "/events"), ("POST", "/cancel")):
        async with asyncio.timeout(5):
            denied = await raw_client.request(method, hidden_url + suffix)
        missing = await raw_client.request(method, missing_url + suffix)
        assert denied.status_code == missing.status_code == 404
        assert denied.json() == missing.json()
    await db.refresh(hidden)
    assert hidden.state == "queued" and not hidden.cancel_requested
    if job_type in ROOM_JOBS:
        # A damaged transport reference must never reclassify a Room job as personal.
        for invalid_reference in (private_run_id, "not-a-uuid"):
            hidden.resource_id = hidden.idempotency_key = invalid_reference
            await db.commit()
            denied = await raw_client.get(hidden_url)
            assert denied.status_code == 404 and denied.json() == missing.json()
