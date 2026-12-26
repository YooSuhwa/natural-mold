"""A held Room instruction follows the requester's genuine connection decision."""

from dataclasses import dataclass, replace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import func, select

from app.agent_runtime.credential_resolution import resolve_llm_api_key_for_agent
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.runtime import get_authz
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.conversation_gate.room_resume import verify_room_graph_command
from app.conversation_gate.room_text import read_room_text_policy
from app.conversation_runs import commands
from app.credentials import service as credential_service
from app.credentials.creation import CredentialCreation
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.credential import Credential
from app.models.room_journal import RoomEvent
from app.models.room_supplement import RoomSupplement
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.services import credential_binding_service
from app.services.conversation_run_state import transition_run
from app.services.room_answer_source import RoomAnswerSlot, read_room_answer_slot
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_timeline_assignments import project_item
from app.services.room_timeline_scope import timeline_scope
from app.services.room_work import dispatch_room_assignment
from app.services.room_work_resume import verify_room_resume_input
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.h01_support import tuples
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.test_room_held_followup import _enable_steer, _register_handler
from tests.rooms.test_room_native_connection_support import (
    CLIENT_SECRET,
    NEWS,
    compile_news_graph,
    seed_personal_news,
)
from tests.rooms.test_room_retry_versions import _send, _start_first_run, scene
from tests.test_conversation_gate_model import _RecordingModel

__all__ = ["scene"]


REQUEST = "Report on room activity."
NEWS_QUERY = "Room reports"
NEWS_CALL_ID = "room_connection_call"


@dataclass(frozen=True, slots=True)
class NewsRun:
    scene: DirectWork
    store: InMemorySaver
    run_id: UUID
    input_id: UUID
    conversation_id: UUID
    assignment_id: UUID
    tool_id: UUID
    credential_id: UUID
    interrupt_id: str


@dataclass(frozen=True, slots=True)
class PausedConnection:
    source: NewsRun
    wait_id: UUID
    slot: RoomAnswerSlot


async def _accept_news_run(
    scene: DirectWork,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    *,
    profile: bool = False,
) -> tuple[DirectWork, UUID, UUID, UUID, UUID, UUID]:
    await _enable_steer(scene, monkeypatch)
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        resolve_llm_api_key_for_agent,
    )
    async with TestSession() as db:
        agent = await db.get_one(Agent, scene.agents[0].id)
        agent.identity_mode = "per_user"
        model_credential = await credential_service.create(
            db,
            CredentialCreation("openai", "Test model", {"api_key": "fixture-model-key"}),
            scene.actor,
        )
        agent.llm_credential_id = model_credential.id
        resource, credential = await seed_personal_news(db, scene.actor, agent)
        await db.commit()
        grants = tuples(
            scene.actor.user_id,
            ("can_use", f"tool:{resource.id}"),
            ("can_use", f"credential:{credential.id}"),
            ("can_use", f"credential:{model_credential.id}"),
            ("can_use", f"llm_model:{agent.model_id}"),
        )
        credential_id = credential.id
    authz = direct_work_authz(scene.room, scene.agents, extra=grants)
    scene = replace(scene, authz=authz)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    await bind_request_authz(authz)
    if profile:
        async with TestSession() as db:
            linked = await credential_binding_service.bind(
                db,
                scene.actor,
                scene.authz,
                resource_type="tool",
                resource_id=resource.id,
                credential_id=credential_id,
            )
            assert linked.profile_id
            await db.commit()
    post = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text=REQUEST,
        recipientIds=[{"kind": "agent", "id": str(scene.agents[0].id)}],
    )
    ids = post.get("assignmentIds")
    assert isinstance(ids, list) and len(ids) == 1, post
    assignment = UUID(ids[0])
    parent, input_id = await _start_first_run(scene, assignment)
    await _register_handler(scene, parent)
    return scene, parent, input_id, assignment, resource.id, credential_id


async def _start_news_run(
    scene: DirectWork,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    *,
    expire: bool,
    profile: bool = False,
) -> NewsRun:
    scene, parent, input_id, assignment, tool_id, credential_id = await _accept_news_run(
        scene, client, test_app, monkeypatch, profile=profile
    )
    store = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: store)
    tool_call = {
        "name": NEWS,
        "args": {"query": NEWS_QUERY},
        "id": NEWS_CALL_ID,
        "type": "tool_call",
    }
    model = _RecordingModel(responses=[AIMessage(content="", tool_calls=[tool_call])])
    async with TestSession() as db:
        context = await room_context_for_run(
            db, parent, actor=scene.actor, input_id=input_id, authz=scene.authz
        )
        run = await db.get_one(ConversationRun, parent)
        config: RunnableConfig = {
            "configurable": run_configurable(
                str(context.conversation_id), parent, context.tenant_id
            )
        }
        policy = await read_room_text_policy(db, scene.actor.tenant_id)
        graph = await compile_news_graph(db, context, policy, model, store, monkeypatch)
        await db.commit()
        if expire:
            (await db.get_one(Credential, credential_id)).status = "expired"
            await db.commit()
        with run_fence_scope(fence_for_run(run)):
            first = await graph.ainvoke({"messages": [HumanMessage(content=REQUEST)]}, config)
        [interrupt] = first["__interrupt__"]
        if expire:
            assert interrupt.value["type"] == "auth_required"
        else:
            assert interrupt.value["action_requests"][0]["name"] == NEWS
        await transition_run(db, run, "interrupted", interrupt_id=interrupt.id)
        await db.commit()
        assert all(
            CLIENT_SECRET not in repr(call) and str(credential_id) not in repr(call)
            for call in model.seen
        )
        return NewsRun(
            scene,
            store,
            parent,
            input_id,
            context.conversation_id,
            assignment,
            tool_id,
            credential_id,
            interrupt.id,
        )


async def _open_connection(
    scene: DirectWork, client: AsyncClient, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> PausedConnection:
    source = await _start_news_run(scene, client, test_app, monkeypatch, expire=True)
    scene = source.scene
    async with TestSession() as db:
        wait = (
            await db.scalars(
                select(RoomQuestionWait).where(RoomQuestionWait.run_id == source.run_id)
            )
        ).one()
        assert (wait.kind, wait.status) == ("connection", "pending")
        wait_id = wait.id
        assert await project_room_statuses(db, scene.actor, scene.room.id) >= 1
        await db.commit()
    async with TestSession() as db:
        slot = await read_room_answer_slot(
            db,
            scene.actor,
            room_id=scene.room.id,
            assignment_id=source.assignment_id,
            wait_id=wait_id,
            authz=scene.authz,
        )
        assert (slot.kind, slot.attempt) == ("connection", 1)
        target = await timeline_scope(
            db,
            scene.actor,
            room_id=scene.room.id,
            assignment_id=source.assignment_id,
            authz=scene.authz,
        )
        event = (
            await db.scalars(
                select(RoomEvent).where(
                    RoomEvent.room_id == scene.room.id,
                    RoomEvent.origin_kind == "wait",
                    RoomEvent.origin_id == wait_id,
                    RoomEvent.status == "pending",
                )
            )
        ).one()
        public = await project_item(db, scene.actor, replace(target, assignment_id=None), event)
        assert public is None or public.answer is None
        row = await project_item(db, scene.actor, target, event)
        assert row is not None and row.answer is not None
        answer = row.answer.model_dump(by_alias=True)
        connection = answer.pop("connection")
        assert connection["resource"]["id"] == str(source.tool_id)
        assert connection["fixable_by"] == "me"
        assert connection["connect"]["credential_id"] is None
        assert "subject_user_id" not in connection
        assert answer == {
            "kind": "connection",
            "attempt": 1,
            "actions": ["retry", "skip", "cancel"],
            "answerToken": slot.token,
        }
        for private in (
            NEWS_QUERY,
            CLIENT_SECRET,
            str(source.credential_id),
            str(source.run_id),
            source.interrupt_id,
        ):
            assert private not in row.model_dump_json(by_alias=True)
    return PausedConnection(source, wait_id, slot)


@pytest.mark.parametrize(
    ("action", "revoke_before_send"),
    [("skip", False), ("cancel", False), ("retry", False), ("skip", True)],
    ids=["skip", "cancel", "retry", "revoked-before-send"],
)
async def test_only_a_resumed_model_call_receives_the_held_connection_instruction(
    scene: DirectWork,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    revoke_before_send: bool,
) -> None:
    external = Mock(side_effect=AssertionError("Unapproved external news request"))
    monkeypatch.setattr("app.agent_runtime.room_news_connection.outbound_http_client", external)
    paused = await _open_connection(scene, client, test_app, monkeypatch)
    source = paused.source
    scene, assignment, parent = source.scene, source.assignment_id, source.run_id
    wait_id, slot = paused.wait_id, paused.slot
    marker = "Include the weekly figure after the connection is resolved."
    key = uuid4()
    follow = await _send(
        client, scene, "room_followup", key, assignmentId=str(assignment), text=marker
    )
    assert follow.get("workStatus") == "held", follow
    assert (
        await _send(client, scene, "room_followup", key, assignmentId=str(assignment), text=marker)
        == follow
    )
    async with TestSession() as db:
        before = (await db.scalars(select(RoomSupplement))).one()
        assert before.delivery_run_id is None and before.dispatched_at is None
        assert (
            await db.scalar(
                select(func.count(ConversationRun.id)).where(
                    ConversationRun.parent_run_id == parent
                )
            )
            == 0
        )
    decision_key = uuid4()
    answer_fields = {
        "assignmentId": str(assignment),
        "waitId": str(wait_id),
        "answerToken": slot.token,
        "answer": {"kind": "connection", "action": action, "attempt": 1},
    }
    decision = await _send(client, scene, "room_answer", decision_key, **answer_fields)
    assert decision.get("waitId") == str(wait_id), decision
    assert await _send(client, scene, "room_answer", decision_key, **answer_fields) == decision
    for value in (
        marker,
        NEWS_QUERY,
        CLIENT_SECRET,
        str(source.credential_id),
        str(parent),
        source.interrupt_id,
        slot.token,
    ):
        assert value not in repr(follow) and value not in repr(decision)
    async with TestSession() as db:
        await dispatch_room_assignment(db, assignment, authz=scene.authz)
        await db.commit()
        child = (
            await db.scalars(select(ConversationRun).where(ConversationRun.parent_run_id == parent))
        ).one()
        link = (
            await db.scalars(select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == child.id))
        ).one()
        assert link.input_id is not None and link.turn_kind == "resume"
        queued = await db.get_one(ConversationRunInput, link.input_id)
        assert set(queued.input_payload) == {"sealed"}
        assert (await db.get_one(RoomQuestionWait, wait_id)).resumed_run_id == child.id
        await transition_run(db, child, "running")
        await db.commit()
        child_id = child.id

    await _register_handler(scene, child_id)
    resumed = _RecordingModel(responses=[AIMessage(content="Done with the report.")])
    async with TestSession() as db:
        child = await db.get_one(ConversationRun, child_id)
        room = await room_context_for_run(
            db, child_id, input_id=queued.id, actor=scene.actor, authz=scene.authz
        )
        pin = await verify_room_resume_input(db, room, queued)
        loaded = await commands.load_command(db, room, queued, child_id)
        conversation = await db.get_one(Conversation, child.conversation_id)
        agent_cfg = AgentConfig(
            "openai",
            "fixture",
            None,
            None,
            "",
            [],
            str(conversation.id),
            org_context=room,
            conversation_gate=pin,
        )
        staged = await commands.prepare_command(
            db, loaded, conversation=conversation, context=room, cfg=agent_cfg
        )
        assert staged.config_transform
        native = Command(resume=staged.input_payload)
        verify_room_graph_command(
            staged.config_transform(agent_cfg), "resume", str(child_id), native
        )
        child_graph = await compile_news_graph(db, room, pin, resumed, source.store, monkeypatch)
        await db.commit()
        config: RunnableConfig = {
            "configurable": run_configurable(str(conversation.id), child_id, room.tenant_id)
        }
        if revoke_before_send:
            accepted = (await db.scalars(select(RoomSupplement))).one()
            assert accepted.delivery_run_id == child_id and accepted.dispatched_at is None
            await credential_binding_service.unbind(
                db, scene.actor, resource_type="tool", resource_id=source.tool_id
            )
            await db.commit()
        with run_fence_scope(fence_for_run(child)):
            if revoke_before_send:
                with pytest.raises(AppError) as stopped:
                    await child_graph.ainvoke(native, config)
                assert stopped.value.status == 404
                last = None
            else:
                last = await child_graph.ainvoke(native, config)
        if last is None:
            await transition_run(db, child, "failed")
        elif action == "retry":
            [again] = last["__interrupt__"]
            assert again.value["attempt"] == 2
            await transition_run(db, child, "interrupted", interrupt_id=again.id)
        else:
            assert not last.get("__interrupt__")
            await transition_run(db, child, "completed")
        await db.commit()
    async with TestSession() as db:
        supplement = (await db.scalars(select(RoomSupplement))).one()
        if action == "skip" and not revoke_before_send:
            assert supplement.dispatched_run_id == child_id and supplement.dispatched_at is not None
            assert sum(m.content == marker for call in resumed.seen for m in call) == 1
        else:
            assert not resumed.seen
            assert supplement.dispatched_at is None and supplement.review_required_at is not None
        assert all(
            CLIENT_SECRET not in repr(call) and str(source.credential_id) not in repr(call)
            for call in resumed.seen
        )
    external.assert_not_called()
    expected = {"http": 404} if revoke_before_send else decision
    assert await _send(client, scene, "room_answer", decision_key, **answer_fields) == expected
    if action == "skip" and not revoke_before_send:
        async with TestSession() as db:
            await credential_binding_service.unbind(
                db, scene.actor, resource_type="tool", resource_id=source.tool_id
            )
            await db.commit()
        assert await _send(client, scene, "room_answer", decision_key, **answer_fields) == {
            "http": 404
        }
