"""Answer an actual pending graph cell through the public, requester-bound command."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TypedDict
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import func, select

from app.agent_runtime.runtime_config import AgentConfig
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.runtime import get_authz
from app.dependencies import get_org_context
from app.models.authz import ResourceGrant
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.models.room_work_wait import RoomQuestionWait
from app.services.conversation_run_state import transition_run
from app.services.room_active_assignments import active_assignments
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_timeline_assignments import project_current_wait, project_item
from app.services.room_timeline_scope import timeline_scope
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.h01_support import tuples
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.test_room_message_commands import send
from tests.rooms.test_room_retry_versions import _send, _start_first_run, scene
from tests.test_ag_ui_pending_checkpoint import Answers, PausedChat, QuestionNode, ask

__all__ = ["scene"]

_QUESTION = {"type": "ask_user", "question": "Which day works?"}


def _choice_node(choices: tuple[str, ...], *, multiple: bool = False) -> QuestionNode:
    from app.agent_runtime.tools.room_question import (
        room_ask_user,
        room_ask_user_with_multiple_choices,
    )

    def node(state: Answers) -> Answers:
        args = {"question": _QUESTION["question"], "options": list(choices)}
        if multiple:
            label = room_ask_user_with_multiple_choices.invoke(
                {**args, "mode": "multi_select", "min_selections": 2, "max_selections": 2}
            )
        else:
            label = room_ask_user.invoke(args)
        return {"answers": [label]}

    return node


class AnswerFields(TypedDict):
    assignmentId: str
    waitId: str
    answerToken: str
    answer: dict[str, object]


@dataclass(frozen=True, slots=True)
class PausedQuestion:
    message_id: UUID
    assignment_id: UUID
    wait_id: UUID
    conversation_id: UUID
    run_id: UUID
    interrupt_id: str
    answer_token: str
    saver: InMemorySaver

    def fields(self, text: str) -> AnswerFields:
        return {
            "assignmentId": str(self.assignment_id),
            "waitId": str(self.wait_id),
            "answerToken": self.answer_token,
            "answer": {"kind": "text", "text": text},
        }


async def _pause(
    client: AsyncClient,
    scene: DirectWork,
    monkeypatch: pytest.MonkeyPatch,
    *,
    before_question: Callable[[UUID], Awaitable[None]] | None = None,
    choices: tuple[str, ...] = (),
    multiple: bool = False,
) -> PausedQuestion:
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    posted = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Request a review",
        recipientIds=[{"kind": "agent", "id": str(scene.agents[0].id)}],
    )
    ids = posted["assignmentIds"]
    assert isinstance(ids, list) and len(ids) == 1
    assignment = UUID(ids[0])
    run_id, _ = await _start_first_run(scene, assignment)
    if before_question is not None:
        await before_question(run_id)
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, run_id)
        conversation = await db.get_one(Conversation, run.conversation_id)
        paused = PausedChat(db, run, conversation, scene.actor, saver)
        graph = paused.graph(
            wait=_choice_node(choices, multiple=multiple) if choices else ask(_QUESTION)
        )
        result = await graph.ainvoke({"answers": []}, paused.config())
        [interrupt] = result["__interrupt__"]
        await transition_run(db, run, "interrupted", interrupt_id=interrupt.id)
        await db.commit()
        row = (
            await db.scalars(
                select(RoomQuestionWait).where(
                    RoomQuestionWait.assignment_id == assignment, RoomQuestionWait.run_id == run_id
                )
            )
        ).one()
        assert row.status == "pending" and row.kind == "question"
        ident, conversation_id = row.id, row.conversation_id
    async with TestSession() as db:
        assert await project_room_statuses(db, scene.actor, scene.room.id) >= 1
        await db.commit()
    token = await _answer_form(scene, assignment, ident, choices=choices, multiple=multiple)
    assert token is not None
    return PausedQuestion(
        UUID(str(posted["messageId"])),
        assignment,
        ident,
        conversation_id,
        run_id,
        interrupt.id,
        token,
        saver,
    )


async def _answer_form(
    scene: DirectWork,
    assignment: UUID,
    ident: UUID,
    *,
    choices: tuple[str, ...] = (),
    multiple: bool = False,
) -> str | None:
    async with TestSession() as db:
        scope = await timeline_scope(
            db, scene.actor, room_id=scene.room.id, assignment_id=assignment, authz=scene.authz
        )
        pending = (
            await db.scalars(
                select(RoomEvent).where(
                    RoomEvent.room_id == scene.room.id,
                    RoomEvent.origin_kind == "wait",
                    RoomEvent.origin_id == ident,
                    RoomEvent.status == "pending",
                )
            )
        ).one()
        assert (pending.ordinal, pending.frame, pending.object_version) == (1, 0, 1)
        summary = await project_item(db, scene.actor, replace(scope, assignment_id=None), pending)
        assert summary is None or summary.answer is None
        descriptor = await project_item(db, scene.actor, scope, pending)
        assert await project_current_wait(db, scene.actor, scope, through=pending.seq - 1) is None
        current = await project_current_wait(db, scene.actor, scope, through=pending.seq)
        if descriptor is None or descriptor.answer is None:
            assert current is None and (summary is None or summary.can_decide is None)
            return None
        assert summary is not None and summary.can_decide is True
        assert current == descriptor
        if multiple:
            assert descriptor.answer.kind == "options"
            assert (descriptor.answer.min_selections, descriptor.answer.max_selections) == (2, 2)
            assert [o.label for o in descriptor.answer.options] == list(choices)
        elif choices:
            assert descriptor.answer.kind == "option"
            assert [(o.index, o.label) for o in descriptor.answer.options] == list(
                enumerate(choices)
            )
        else:
            assert descriptor.answer.kind == "text"
        assert descriptor.answer.prompt == "Which day works?"
        return descriptor.answer.answer_token


def _receipt(resp: Response, question: PausedQuestion, text: str) -> dict[str, object]:
    assert resp.status_code == 200, resp.text
    frames = [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]
    assert [item["type"] for item in frames] == ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]
    assert frames[1]["name"] == "moldy.command_receipt"
    body = frames[1]["value"]
    assert body["status"] == "accepted" and body["operation"] == "room_answer"
    for private in (
        text,
        question.interrupt_id,
        question.answer_token,
        str(question.conversation_id),
        str(question.run_id),
    ):
        assert private not in resp.text
    return body


async def _count() -> int:
    async with TestSession() as db:
        return (
            await db.scalars(
                select(func.count(RoomCommandReceipt.id)).where(
                    RoomCommandReceipt.operation == "room_answer"
                )
            )
        ).one()


async def test_public_answer_records_only_the_requesters_exact_question_once(
    scene: DirectWork, client: AsyncClient, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    question = await _pause(client, scene, monkeypatch)
    async with TestSession() as db:
        scope = await timeline_scope(db, scene.actor, room_id=scene.room.id, authz=scene.authz)
        [active] = (await active_assignments(db, scene.actor, scope, include_decisions=True)).items
        assert (active.assignment_id, active.wait_reason, active.can_decide) == (
            question.assignment_id,
            "question",
            True,
        )
    key = str(uuid4())
    text = "Friday afternoon"
    payload = question.fields(text)
    room = str(scene.room.id)
    manager = unit_context(OTHER_USER_ID)
    rights = tuples(
        manager.user_id,
        ("can_view", f"room:{room}"),
        ("can_manage_work", f"room:{room}"),
        ("can_request", f"room:{room}"),
        ("can_run", f"agent:{scene.agents[0].id}"),
    )
    authz = direct_work_authz(scene.room, scene.agents, extra=rights)
    async with TestSession() as db:
        db.add(
            ResourceGrant(
                tenant_id=manager.tenant_id,
                org_id=manager.org_id,
                resource_type="room",
                resource_id=scene.room.id,
                relation="manager",
                principal_type="user",
                principal_id=manager.user_id,
            )
        )
        await seed_confirmed_membership(db, manager.user_id, scene.room)
        await db.commit()
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    monkeypatch.setitem(test_app.dependency_overrides, get_org_context, lambda: manager)
    denied = await send(client, room, "room_answer", key=key, **payload)
    assert denied.status_code == 404
    assert await _count() == 0
    monkeypatch.setitem(test_app.dependency_overrides, get_org_context, lambda: scene.actor)
    for field, wrong in (
        ("assignmentId", str(uuid4())),
        ("waitId", str(uuid4())),
        ("answerToken", "0" * 64),
    ):
        refused = await send(client, room, "room_answer", key=key, **{**payload, field: wrong})
        assert refused.status_code in (404, 409)
    assert await _count() == 0
    for invalid in (
        {"kind": "text", "text": text, "optionIndex": 0},
        {"kind": "connection", "action": "approve", "attempt": 1},
        {"kind": "text", "text": "   "},
    ):
        invalid_response = await send(
            client, room, "room_answer", key=key, **{**payload, "answer": invalid}
        )
        assert invalid_response.status_code == 422
    assert await _count() == 0
    accepted = _receipt(await send(client, room, "room_answer", key=key, **payload), question, text)
    replay = _receipt(await send(client, room, "room_answer", key=key, **payload), question, text)
    assert accepted == replay and await _count() == 1
    changed = await send(client, room, "room_answer", key=key, **question.fields("Monday"))
    competing = await send(client, room, "room_answer", key=str(uuid4()), **payload)
    assert (changed.status_code, competing.status_code) == (409, 409)
    async with TestSession() as db:
        stored = await db.get_one(RoomQuestionWait, question.wait_id)
        assert stored.status == "answered" and stored.answer_encrypted
        assert text not in stored.answer_encrypted
        assert (
            await db.scalar(
                select(func.count())
                .select_from(ConversationRun)
                .where(ConversationRun.parent_run_id == question.run_id)
            )
            == 0
        )
    assert await _answer_form(scene, question.assignment_id, question.wait_id) is None
    assert await _count() == 1

    deletion = await _send(
        client, scene, "room_delete", uuid4(), messageId=str(question.message_id), expectedVersion=1
    )
    assert deletion["messageVersion"] == 2
    hidden = await send(client, room, "room_answer", key=key, **payload)
    assert hidden.status_code == 404 and str(accepted["receiptId"]) not in hidden.text
    assert await _count() == 1


@pytest.mark.parametrize("held", [False, True], ids=["open", "reopened"])
async def test_accepted_text_answer_resumes_only_its_named_parent(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    await _assert_current_question_resume(scene, client, monkeypatch, held=held)


@pytest.mark.parametrize("custom_text", [False, True], ids=["checkboxes", "custom-text"])
async def test_multiple_choices_or_custom_text_resume_the_original_question(
    scene: DirectWork,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    custom_text: bool,
) -> None:
    await _assert_current_question_resume(
        scene,
        client,
        monkeypatch,
        choices=("Monday", "Tuesday", "Friday"),
        custom_option_text=custom_text,
        multiple=True,
    )


async def _assert_current_question_resume(
    scene: DirectWork,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    held: bool = False,
    choices: tuple[str, ...] = (),
    custom_option_text: bool = False,
    multiple: bool = False,
) -> None:
    from app.authz.room_execution_scope import room_context_for_run
    from app.conversation_gate.decisions import GateRejected
    from app.conversation_gate.room_resume import require_room_resume, verify_room_graph_command
    from app.conversation_runs import commands
    from app.database import bind_tenant
    from app.feature_settings import PROJECTS_ROOMS, with_feature
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.organization import Tenant
    from app.models.room_work import RoomAssignment
    from app.models.room_work_execution import RoomAssignmentRun
    from app.services.room_run_news_selection import bind_configured_room_news
    from app.services.room_work import dispatch_room_assignment
    from app.services.room_work_lifecycle import reconcile_room_assignment_lifecycle
    from app.services.room_work_resume import verify_room_resume_input

    target = await _pause(client, scene, monkeypatch, choices=choices, multiple=multiple)
    if held:
        async with TestSession() as db:
            company = await db.get_one(Tenant, scene.actor.tenant_id)
            company.settings = with_feature(company.settings, PROJECTS_ROOMS, False)
            await db.commit()
        token = await _answer_form(scene, target.assignment_id, target.wait_id)
        assert token == target.answer_token
    choose_option = bool(choices) and not custom_option_text and not multiple
    answer = choices[1] if choose_option else "Continue with the revised schedule"
    fields = target.fields(answer)
    if choose_option:
        fields["answer"] = {"kind": "option", "optionIndex": 1}
    if multiple:
        for invalid in ([0], [0, 0], [0, 1, 2], [1, 4]):
            malformed = {**fields, "answer": {"kind": "options", "optionIndices": invalid}}
            rejected = await send(client, str(scene.room.id), "room_answer", **malformed)
            assert rejected.status_code == 422
        if not custom_option_text:
            answer = "\n".join((choices[0], choices[2]))
            fields["answer"] = {"kind": "options", "optionIndices": [2, 0]}
    submitted = await send(client, str(scene.room.id), "room_answer", **fields)
    _receipt(submitted, target, answer)
    model_use = tuples(scene.actor.user_id, ("can_use", f"llm_model:{scene.agents[0].model_id}"))
    authz = direct_work_authz(scene.room, scene.agents, extra=model_use)
    await bind_request_authz(authz)
    if held:
        async with TestSession() as db:
            pending = await db.get_one(RoomAssignment, target.assignment_id)
            wait = await db.get_one(RoomQuestionWait, target.wait_id)
            assert (pending.status, pending.wait_reason, pending.hold_reason) == (
                "waiting",
                "held",
                "question",
            )
            assert wait.status == "answered" and wait.resumed_run_id is None
            assert (
                await db.scalar(
                    select(ConversationRun.id).where(ConversationRun.parent_run_id == target.run_id)
                )
                is None
            )
            company = await db.get_one(Tenant, scene.actor.tenant_id)
            company.settings = with_feature(company.settings, PROJECTS_ROOMS, True)
            await db.commit()
            await bind_tenant(db, scene.actor)
            assert await reconcile_room_assignment_lifecycle(db, target.assignment_id, authz=authz)
            await db.commit()
    for _ in range(2):
        async with TestSession() as db:
            await dispatch_room_assignment(db, target.assignment_id, authz=authz)
            await db.commit()
    async with TestSession() as db:
        child = (
            await db.scalars(
                select(ConversationRun).where(ConversationRun.parent_run_id == target.run_id)
            )
        ).one()
        assert child.source == "resume" and child.conversation_id == target.conversation_id
        assert child.interrupt_id == target.interrupt_id and child.user_id == scene.actor.user_id
        slot = await db.get_one(RoomQuestionWait, target.wait_id)
        assert (slot.status, slot.resumed_run_id, slot.answer_encrypted) == (
            "resumed",
            child.id,
            None,
        )
        link = (
            await db.scalars(select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == child.id))
        ).one()
        assert link.assignment_id == target.assignment_id and link.parent_run_id == target.run_id
        assert link.input_id is not None
        queued = await db.get_one(ConversationRunInput, link.input_id)
        assert queued.run_id == child.id and queued.source == "resume"
        assert set(queued.input_payload) == {"sealed"} and answer not in repr(queued.input_payload)
        context = await room_context_for_run(db, child.id, input_id=queued.id, authz=authz)
        pin = await verify_room_resume_input(db, context, queued)
        assert pin.surface == "room_text"
        await bind_configured_room_news(db, child, context, None)
        with pytest.raises(GateRejected):
            await bind_configured_room_news(db, child, context, (uuid4(), uuid4()))
        opened = await commands.load_command(db, context, queued, child.id)
        assert opened.parent is not None
        assert opened.parent.id == target.run_id
        conversation = await db.get_one(Conversation, target.conversation_id)
        cfg = AgentConfig(
            "openai",
            "fixture",
            None,
            None,
            "",
            [],
            str(conversation.id),
            org_context=context,
            conversation_gate=pin,
        )
        if choose_option:
            intent = opened.payload["room_answer_decision"]
            assert (intent["kind"], intent["optionIndex"], intent["text"]) == ("option", 1, answer)
            for change in (
                {"optionIndex": 0},
                {"text": choices[0]},
                {"text": choices[0], "optionIndex": 0},
                {"token": "0" * 64},
            ):
                changed = replace(
                    opened, payload={**opened.payload, "room_answer_decision": {**intent, **change}}
                )
                with pytest.raises(GateRejected):
                    await commands.prepare_command(
                        db, changed, conversation=conversation, context=context, cfg=cfg
                    )
            # Identical text must not turn a choice receipt into a custom answer.
            typed_intent = {**intent, "kind": "text"}
            del typed_intent["optionIndex"]
            converted = replace(
                opened, payload={**opened.payload, "room_answer_decision": typed_intent}
            )
            with pytest.raises(GateRejected):
                await commands.prepare_command(
                    db, converted, conversation=conversation, context=context, cfg=cfg
                )
        prepared = await commands.prepare_command(
            db, opened, conversation=conversation, context=context, cfg=cfg
        )
        assert prepared.input_payload == {
            target.interrupt_id: {"decisions": [{"type": "respond", "message": answer}]}
        }
        assert prepared.config_transform is not None
        cfg = prepared.config_transform(cfg)
        resume = Command(resume=prepared.input_payload)
        verify_room_graph_command(cfg, "resume", str(child.id), resume)
        with pytest.raises(GateRejected):
            verify_room_graph_command(
                replace(cfg, conversation_gate=None), "resume", str(child.id), resume
            )
        with pytest.raises(GateRejected):
            require_room_resume(cfg, uuid4(), prepared.input_payload)
        with pytest.raises(GateRejected):
            verify_room_graph_command(
                cfg,
                "resume",
                str(child.id),
                Command(resume=prepared.input_payload, update={"messages": []}),
            )
        chat = PausedChat(db, child, conversation, context, target.saver)
        graph = chat.graph(
            wait=_choice_node(choices, multiple=multiple) if choices else ask(_QUESTION)
        )
        result = await graph.ainvoke(resume, chat.config())
        expected = answer if choices else prepared.input_payload[target.interrupt_id]
        assert result["answers"] == [expected]
        assert not result.get("__interrupt__")
