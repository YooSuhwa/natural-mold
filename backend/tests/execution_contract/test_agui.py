import pytest
from sqlalchemy import select

from app.config import settings
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Effect, ExecutionRequest, Participant, Reservation
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_conversations_router import scripted_chat as scripted_chat
from tests.test_memory_recall_chat_outage import (
    test_regular_chat_completes_with_only_keyword_memory_after_embedding_outage as exercise,
)


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
async def test_agui_trial(client, db, monkeypatch, tmp_path, completed_local_run, mode):
    monkeypatch.setattr(settings, "execution_contract_mode", mode)
    monkeypatch.setattr(settings, "execution_contract_trials", {TEST_TENANT_ID: [TEST_ORG_ID]})
    await exercise(client, db, monkeypatch, tmp_path, completed_local_run)
    runs = (await db.scalars(select(ConversationRun))).all()
    assert len(runs) == 1 and runs[0].status == "completed"
    requests = (await db.scalars(select(ExecutionRequest))).all()
    actors = (await db.scalars(select(Participant))).all()
    assert not (await db.scalars(select(Reservation))).all()
    assert not (await db.scalars(select(Effect))).all()
    if mode == "enforce":
        assert runs[0].execution_contract_version == 1
        assert len(requests) == len(actors) == 1
        assert requests[0].state == "succeeded" and requests[0].root_run_id == runs[0].id
        assert actors[0].request_id == requests[0].request_id
    else:
        assert not requests and not actors and not runs[0].execution_contract_version


@pytest.mark.parametrize("revoke", [False, True])
async def test_g04_stop_before_first_publish(client, db, monkeypatch, scripted_chat, revoke):
    from app.models.organization import OrganizationMember
    from app.services import conversation_run_execution as execution
    from tests.conftest import TEST_USER_ID, TestSession
    from tests.test_conversations_router import _seed_agent, _seed_conversation, _send_chat

    aid, _ = await _seed_agent(with_credential=True)
    cid = await _seed_conversation(aid)
    audit = execution._record_run_audit

    async def before_audit(**kwargs):
        if revoke and kwargs["status"] == "running":
            async with TestSession() as session:
                member = await session.get_one(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
                member.status = "removed"
                await session.commit()
        await audit(**kwargs)

    monkeypatch.setattr(execution, "_record_run_audit", before_audit)
    response = await _send_chat(client, cid, "hello")
    run = (await db.scalars(select(ConversationRun))).one()
    request = (await db.scalars(select(ExecutionRequest))).one()
    if revoke:
        assert not scripted_chat and "Hello" not in response.text
        assert run.status == request.state == "failed"
        assert run.error_code == "authority_revoked"
    else:
        assert run.status == "completed" and request.state == "succeeded"
        assert len(scripted_chat) == 1 and "Hello" in response.text
