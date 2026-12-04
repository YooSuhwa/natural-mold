"""A decided room wait becomes exactly one sealed command on its next physical run."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.runtime_config import AgentConfig
from app.approvals import room_questions, room_waits
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import read_admission_policy
from app.conversation_runs import commands, site
from app.guardrails.pinning import ADMISSION_METADATA_KEY, RUN_METADATA_KEY, pin_run_guardrails
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.services.room_work import dispatch_room_assignment
from app.services.room_work_resume import verify_room_resume_input
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.test_room_wait_recording import (  # noqa: PLC2701
    APPROVAL,
    CONNECT,
    _interrupt,
    _record,
)
from tests.test_ag_ui_pending_checkpoint import PausedChat, ask


@pytest.mark.parametrize(("kind", "worker"), [("approval", False), ("connection", True)])
async def test_dispatch_restores_a_sealed_named_answer(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, kind: str, worker: bool
) -> None:
    await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    rows = await seed_unit_room_execution(db)
    policy = await read_admission_policy(db, rows.actor.tenant_id)
    rows.input.admission_policy_version = policy.version
    rows.input.admission_policy_snapshot = policy.to_snapshot()
    rows.input.admission_inspection_status = "not_required"
    rows.run.metadata_json = {
        ADMISSION_METADATA_KEY: policy.to_snapshot(),
        RUN_METADATA_KEY: {
            "rules": None,
            "tool_risk": None,
            "conversation_gate": policy.to_snapshot(),
        },
    }
    rows.conversation.runtime_policy_source = "stored"
    rows.run.runtime_policy_source = rows.conversation.runtime_policy_source
    rows.request.run_count = 1
    marker = await _interrupt(db, rows, saver, APPROVAL if kind == "approval" else CONNECT)
    assert await _record(db, rows) == kind
    rows.assignment.status = "waiting"
    rows.assignment.wait_reason = kind
    await db.commit()
    if kind == "approval":
        receipt = (await db.scalars(select(ApprovalRequest))).one()
        await room_waits.decide_room_approval(
            db, receipt, decisions=[{"type": "reject"}], actor=rows.actor
        )
        expected = {"decisions": [{"type": "reject"}]}
    else:
        receipt = (await db.scalars(select(RoomQuestionWait))).one()
        await room_questions.answer_room_connection(
            db, receipt.id, actor=rows.actor, action="cancel", attempt=1
        )
        expected = {"decisions": [{"type": "respond", "message": "cancel", "attempt": 1}]}
    await db.commit()
    monkeypatch.setattr(site, "runs_on_worker", AsyncMock(return_value=worker))
    if worker:
        # A failed handoff rolls back the run, command, slot, budget and receipt consumption.
        identifiers = (rows.assignment.id, receipt.id)
        with monkeypatch.context() as patch:
            patch.setattr(
                "app.services.room_work_resume.enqueue_run",
                AsyncMock(side_effect=RuntimeError("worker handoff failed")),
            )
            with pytest.raises(RuntimeError, match="worker handoff failed"):
                await dispatch_room_assignment(db, identifiers[0])
        await db.rollback()
        assert (
            await db.scalar(select(ConversationRun.id).where(ConversationRun.source == "resume"))
            is None
        )
        wait = await db.get_one(RoomQuestionWait, identifiers[1])
        assert wait.status == "answered" and wait.resumed_run_id is None and wait.answer_encrypted
        for row in (rows.assignment, rows.request, rows.conversation, rows.input, rows.run):
            await db.refresh(row)
    await dispatch_room_assignment(db, rows.assignment.id)
    await db.commit()
    await dispatch_room_assignment(db, rows.assignment.id)
    await db.commit()
    run = (
        await db.scalars(select(ConversationRun).where(ConversationRun.source == "resume"))
    ).one()
    queued = (
        await db.scalars(select(ConversationRunInput).where(ConversationRunInput.run_id == run.id))
    ).one()
    mapped = (
        await db.scalars(select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == run.id))
    ).one()
    assert mapped.assignment_id == rows.assignment.id and mapped.input_id == queued.id
    assert mapped.parent_run_id == run.parent_run_id == rows.run.id
    assert (run.interrupt_id, run.run_source, run.input_preview) == (marker, "CHAT", None)
    assert (queued.source, queued.status, set(queued.input_payload)) == (
        "resume",
        "claimed",
        {"sealed"},
    )
    assert queued.id != rows.input.id and receipt.resumed_run_id == run.id
    jobs = list(await db.scalars(select(Job).where(Job.type == site.ROOM_RUN_JOB)))
    assert [job.payload for job in jobs] == (
        [{"run_id": str(run.id), "input_id": str(queued.id)}] if worker else []
    )
    context = await room_context_for_run(db, run.id, input_id=queued.id)
    # Worker claim reads status before reopening the sealed command in the same session.
    run_id = run.id
    db.expunge(run)
    run = (
        await db.scalars(
            select(ConversationRun)
            .where(ConversationRun.id == run_id)
            .options(load_only(ConversationRun.status, raiseload=True))
        )
    ).one()
    assert "parent_run_id" in inspect(run).unloaded
    assert await verify_room_resume_input(db, context, queued) == policy
    stored = await commands.load_command(db, context, queued, run.id)
    assert stored.parent is not None
    cfg = AgentConfig(
        "openai", "fixture", None, None, "", [], str(rows.conversation.id), org_context=context
    )
    prepared = await commands.prepare_command(
        db, stored, conversation=rows.conversation, context=context, cfg=cfg
    )
    assert prepared.input_payload == {marker: expected}
    chat = PausedChat(db, run, rows.conversation, context, saver)
    graph = chat.graph(wait=ask(APPROVAL if kind == "approval" else CONNECT))
    result = await graph.ainvoke(Command(resume=prepared.input_payload), chat.config())
    assert result["answers"] == [expected]

    guardrails = await pin_run_guardrails(
        db,
        run_id=run.id,
        conversation_id=rows.conversation.id,
        context=context,
        agent_id=rows.agent.id,
        runtime_profile="standard",
        resume=True,
    )
    assert guardrails.conversation_gate == policy
    context = await room_context_for_run(db, run.id, input_id=queued.id)
    queued.attachment_ids = [str(uuid4())]
    with pytest.raises(GateRejected):
        await verify_room_resume_input(db, context, queued)
