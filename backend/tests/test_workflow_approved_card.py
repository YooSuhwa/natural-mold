"""A workflow can start in a later run than the message that requested it."""

from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_v1_issuance import public_tool_call_id
from app.approvals import recording, service
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.approval_grant import ApprovalGrant
from app.models.conversation_run import ConversationRun
from app.models.workflow import WorkflowRun, WorkflowVersion
from app.tool_gateway.approval_targets import ApprovalTarget, Subject
from app.tool_gateway.approvals import consume
from app.workflows.chat_tool import tool_name
from tests.authz.agent_execution_runtime_fixture import seed_runtime_run
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, make_agent
from tests.test_workflow_chat_tool import _published

_LOOKUP = "/api/workflow-runs/by-tool-call"


@pytest.mark.parametrize("decision", ["approve", "edit"])
async def test_workflow_card_follows_only_its_consumed_approval(
    client: AsyncClient, db: AsyncSession, decision: Literal["approve", "edit"]
) -> None:
    original, agent, conversation = await seed_runtime_run()
    origin = await db.merge(original)
    origin.status = "interrupted"
    origin.is_active = False
    origin.interrupt_id = "proposal"
    origin.run_source = "CHAT"
    public, message, raw = "original-turn", "assistant-message", "provider-call"
    db.add(
        AgUiCommandReceipt(
            conversation_id=conversation.id,
            public_run_id=public,
            user_id=TEST_USER_ID,
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            run_id=origin.id,
            request_digest="1" * 64,
        )
    )
    await db.commit()
    workflow = await _published(client, db, str(agent.id))
    workflow_id = UUID(workflow["id"])
    version = await db.scalar(
        select(WorkflowVersion.id).where(WorkflowVersion.workflow_id == workflow_id)
    )
    name = tool_name(workflow_id)
    target = ApprovalTarget("builtin:" + name, 1, "b" * 64)
    args = {"inquiry": "주소를 확인합니다."}
    payload = {
        "action_requests": [{"name": name, "tool_call_id": raw, "args": args}],
        "review_configs": [
            {
                "action_name": name,
                "allowed_decisions": ["approve", "edit", "reject"],
                "approval_target": target.identity(),
            }
        ],
    }
    [card] = await service.record_pending(
        db,
        origin,
        [service.PendingInterrupt("proposal", payload)],
        origin=service.RunOrigin("고객 상담"),
        secret_values=[],
    )
    resumed = ConversationRun(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        user_id=TEST_USER_ID,
        conversation_id=conversation.id,
        agent_id=agent.id,
        parent_run_id=origin.id,
        source="resume",
        run_source="CHAT",
        status="interrupted",
        interrupt_id="review",
    )
    db.add(resumed)
    await db.flush()
    approved = args if decision == "approve" else {"inquiry": "서울 주소를 확인합니다."}
    choice: dict[str, object] = {"type": decision}
    if decision == "edit":
        choice["edited_action"] = {"name": name, "args": approved}
    await recording.claim_resume(
        db,
        parent_run_id=origin.id,
        responses={"proposal": {"decisions": [choice]}},
        actor_id=TEST_USER_ID,
        resumed_run_id=resumed.id,
    )
    grant = await db.scalar(
        select(ApprovalGrant).where(ApprovalGrant.approval_request_id == card.id)
    )
    assert grant is not None
    run = WorkflowRun(
        workflow_id=workflow_id,
        version_id=version,
        user_id=TEST_USER_ID,
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        status="waiting",
        input=approved,
        started_from="chat_tool",
        parent_conversation_id=conversation.id,
        parent_conversation_run_id=resumed.id,
        parent_tool_call_id=raw,
    )
    db.add(run)
    await db.commit()
    params = {
        "conversation_id": str(conversation.id),
        "physical_run_id": str(origin.id),
        "message_id": message,
        "tool_call_id": public_tool_call_id(public, None, message, raw),
    }
    assert (await client.get(_LOOKUP, params=params)).status_code == 404
    assert await consume(
        db,
        scope=Subject(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID),
        grant_id=grant.id,
        asked_run_id=origin.id,
        run_id=resumed.id,
        call_id=raw,
        args_digest=grant.args_digest,
        target=target,
    )
    await db.commit()
    found = await client.get(_LOOKUP, params=params)
    assert found.status_code == 200, found.text
    assert found.json()["id"] == str(run.id)
    for changed in (
        {"message_id": "another-message"},
        {"physical_run_id": str(uuid4())},
        {"tool_call_id": public_tool_call_id(public, None, message, "other-call")},
    ):
        assert (await client.get(_LOOKUP, params={**params, **changed})).status_code == 404
    run.status = "completed"
    await db.commit()
    assert (await client.get(_LOOKUP, params=params)).json()["status"] == "completed"
    for row in (run, origin, resumed):
        for column in ("user_id", "org_id", "tenant_id"):
            original_value = getattr(row, column)
            setattr(row, column, uuid4())
            await db.commit()
            response = await client.get(_LOOKUP, params=params)
            assert response.status_code == 404, (type(row).__name__, column)
            setattr(row, column, original_value)
    await db.commit()
    assert (await client.get(_LOOKUP, params=params)).json()["id"] == str(run.id)
    resumed.source = "start"
    await db.commit()
    assert (await client.get(_LOOKUP, params=params)).status_code == 404
    resumed.source = "resume"
    other_agent = await make_agent(db, model_id=agent.model_id)
    for wrong_agent in (None, other_agent.id):
        resumed.agent_id = wrong_agent
        await db.commit()
        assert (await client.get(_LOOKUP, params=params)).status_code == 404
    resumed.agent_id = agent.id
    grant.resource_key = "builtin:workflow_another"
    await db.commit()
    assert (await client.get(_LOOKUP, params=params)).status_code == 404
