"""The Room worker's installed lease graph must park the actual question tool."""

from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select

from app.agent_runtime.credential_resolution import resolve_llm_api_key_for_agent
from app.approvals import room_recording
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_input, room_context_for_run
from app.authz.runtime import get_authz
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.conversation_gate.room_plan import ROOM_PLAN_SAVED, ROOM_PLAN_TOOL
from app.dependencies import CurrentUser
from app.guardrails.pinning import pin_run_guardrails
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.model import Model
from app.models.room_work_wait import RoomQuestionWait
from app.services.agent_execution_runtime import (
    RuntimeOwnershipRequest,
    materialize_prepared_execution,
)
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.prepared_run_adapter import (
    PreparedRunRequest,
    PreparedRunResolver,
    chat_config_resolver,
)
from app.services.room_answer_source import read_room_answer_slot
from app.services.room_work import dispatch_room_assignment
from tests.authz import prepared_materialization_testkit as kit
from tests.authz.f05_support import secret
from tests.authz.h01_support import tuples
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.test_room_retry_versions import _send, scene

__all__ = ["scene"]


@pytest.mark.parametrize("control", ["question", "peer_question", "plan"])
async def test_worker_prepares_a_native_control_from_a_direct_room_post(
    control: str,
    client: AsyncClient,
    scene: DirectWork,
    test_app: FastAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = kit.fresh_registry(monkeypatch)
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        resolve_llm_api_key_for_agent,
    )
    agent = scene.agents[0]
    async with TestSession() as db:
        model = await db.get_one(Model, agent.model_id)
        credential = await secret(db, scene.actor.user_id, "question-lease-fixture", "openai")
        model.default_credential_id = credential.id
        model.provider = "openai"
        model.cost_per_input_token = model.cost_per_output_token = Decimal(0)
        await db.commit()
    rights = tuples(
        scene.actor.user_id,
        ("can_use", f"llm_model:{model.id}"),
        ("can_use", f"credential:{credential.id}"),
    )
    authz = direct_work_authz(scene.room, scene.agents, extra=rights)
    await bind_request_authz(authz)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    prompt = "Prepare a review"
    post = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text=prompt,
        recipientIds=[{"kind": "agent", "id": str(agent.id)}],
    )
    ids = post["assignmentIds"]
    assert isinstance(ids, list) and len(ids) == 1
    assignment_id = UUID(ids[0])
    async with TestSession() as db:
        delivery = await dispatch_room_assignment(db, assignment_id, authz=authz)
        assert delivery.input_id is not None
        input_id = delivery.input_id
        await db.commit()
        pending = await room_context_for_input(db, input_id, actor=scene.actor, authz=authz)
        claim = await claim_next_input(db, conversation_id=pending.conversation_id, context=pending)
        assert claim is not None
        run_id = claim.run.id
        await db.commit()
        room = await room_context_for_run(
            db, run_id, input_id=input_id, actor=scene.actor, authz=authz
        )
        await pin_run_guardrails(
            db,
            run_id=run_id,
            conversation_id=room.conversation_id,
            context=room,
            agent_id=agent.id,
            runtime_profile="standard",
            resume=False,
        )
        await db.commit()
    for module in ("room_model_materials", "room_model_supplements", "model_middleware"):
        monkeypatch.setattr(
            f"app.conversation_gate.{module}.tenant_session", lambda actor: TestSession()
        )

    monkeypatch.setattr(
        "app.agent_runtime.room_peer_tool.tenant_session", lambda actor: TestSession()
    )
    user = CurrentUser(room.user_id, "requester@example.test", "Requester")
    resolver = PreparedRunResolver(
        PreparedRunRequest(
            room,
            chat_config_resolver(user, room),
            tmp_path / "runs",
            messages_history=[{"role": "user", "content": prompt}],
        )
    )
    question = "Which draft should I review?"
    call = AIMessage(
        "", tool_calls=[{"name": "ask_user", "args": {"question": question}, "id": "call_question"}]
    )
    if control == "peer_question":
        call = AIMessage(
            "",
            tool_calls=[
                {
                    "name": "ask_room_agent",
                    "args": {"target_id": str(scene.agents[1].id), "question": question},
                    "id": "call_peer_question",
                }
            ],
        )
    replies = [call]
    if control == "plan":
        replies = [
            AIMessage(
                "",
                tool_calls=[
                    {
                        "name": ROOM_PLAN_TOOL,
                        "id": "call_plan",
                        "args": {
                            "todos": [{"content": "Review the draft", "status": "in_progress"}]
                        },
                    }
                ],
            ),
            AIMessage("The draft is ready for review."),
        ]
    provider = kit.ScriptedFactory({model.model_name: replies})
    lease = await materialize_prepared_execution(
        RuntimeOwnershipRequest(run_id, room.conversation_id, room.agent_id, room),
        prepare_inputs=resolver,
        schedule=AsyncMock(),
        seams=kit.seams(provider),
    )
    try:
        async with TestSession() as db:
            run = await db.get_one(ConversationRun, run_id)
            assert run.runtime_materialization_sha256 == lease.digest
            with run_fence_scope(fence_for_run(run)):
                state = await lease.runnable.ainvoke(
                    {"messages": list(lease.messages)}, dict(lease.config)
                )
            if control == "plan":
                assert "__interrupt__" not in state
                [message] = [item for item in state["messages"] if isinstance(item, ToolMessage)]
                assert (message.name, message.tool_call_id, message.content) == (
                    ROOM_PLAN_TOOL,
                    "call_plan",
                    ROOM_PLAN_SAVED,
                )
                assert [model.model_name, model.model_name] == kit.SENDS
                return
            [native] = state["__interrupt__"]
            if control == "peer_question":
                from app.models.room_peer_delegation import RoomPeerDelegation
                from app.models.room_work import RoomAssignment

                assert native.value["type"] == "room_peer_wait"
                receipt = await db.get_one(RoomPeerDelegation, UUID(native.value["receipt_id"]))
                assert (
                    receipt.parent_run_id == run_id
                    and receipt.target_agent_id == scene.agents[1].id
                )
                await transition_run(db, run, "interrupted", interrupt_id=native.id)
                await db.commit()
                assignment = await db.get_one(RoomAssignment, assignment_id)
                assert assignment.wait_reason == "peer_reply"
                return
            assert native.value == {"type": "ask_user", "question": question}
            assert [model.model_name] == kit.SENDS
            await transition_run(db, run, "interrupted", interrupt_id=native.id)
            await db.commit()
            assert not await db.scalar(
                select(ConversationRunToolReceipt.tool_call_id).where(
                    ConversationRunToolReceipt.run_id == run_id,
                    ConversationRunToolReceipt.tool_call_id == "call_question",
                )
            )
            wait = (
                await db.scalars(select(RoomQuestionWait).where(RoomQuestionWait.run_id == run_id))
            ).one()
            assert wait.status == "pending" and wait.interrupt_id == native.id
            bound = await room_context_for_run(
                db, run_id, input_id=input_id, actor=scene.actor, authz=authz
            )
            [slot] = await room_recording.room_checkpoint_interrupts(db, run, bound)
            assert room_recording.product_question_value(slot) == native.value
            answer = await read_room_answer_slot(
                db,
                scene.actor,
                room_id=room.room_id,
                assignment_id=assignment_id,
                wait_id=wait.id,
                authz=authz,
            )
            assert answer.kind == "text" and answer.prompt == question
    finally:
        await registry.terminalize(run_id)
