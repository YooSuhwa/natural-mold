"""G-02: a resume that only ends the run passes the blocked gate (plan 12.3; G-02).

``auth_required`` ``cancel`` and HITL reject-all answers skip ``require_agent_ready`` so
the user can always leave a pending interrupt of a ``blocked`` agent; ``retry``, approvals
and mixed answers keep ``409 agent_not_ready``.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.service import PendingInterrupt, RunOrigin, record_pending
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.runtime import get_authz
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.schemas.conversation_resume import InputRespondParams
from app.services import ag_ui_accept_resume, conversation_resume_execution, readiness_cache
from app.services.readiness_gate import abandons_run
from tests.authz.d04_support import add_tool
from tests.authz.e01_support import THIRD_USER_ID, add_agent, add_member, seed
from tests.authz.e08_support import add_conversation
from tests.authz.f05_support import CALLER
from tests.authz.g01_support import enforce, link_tool, runnable
from tests.authz.g03_support import ag_ui_resume_input, auth_payload, stub_pending_checkpoint
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context

CANCEL = {"type": "respond", "message": "cancel"}
REJECT = {"type": "reject", "message": "no"}
REVIEW = {
    "action_requests": [{"name": "write_file", "args": {}}],
    "review_configs": [{"action_name": "write_file", "allowed_decisions": ["approve", "reject"]}],
}
QUESTION = {"type": "ask_user", "question": "Which day?", "options": []}
GATED = [
    (auth_payload(), {**CANCEL, "attempt": 1}, 418),
    (REVIEW, REJECT, 418),
    (auth_payload(), {"type": "respond", "message": "retry", "attempt": 1}, 409),
    (REVIEW, {"type": "approve"}, 409),
    (QUESTION, CANCEL, 409),
]


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> AsyncIterator[None]:
    await seed(db)
    await add_member(db, THIRD_USER_ID)
    readiness_cache.invalidate_all()
    yield
    readiness_cache.invalidate_all()


@pytest.mark.parametrize(
    ("answers", "exits"),
    [
        ([CANCEL], True),
        ([{"decisions": [CANCEL]}], True),
        ([{"decisions": [REJECT, REJECT]}], True),
        ([{"decisions": [CANCEL]}, {"decisions": [REJECT]}], True),
        ([{"type": "respond", "message": "retry"}], False),
        ([{"type": "respond", "message": "skip"}], False),
        ([{"decisions": [REJECT, {"type": "approve"}]}], False),
        ([{"decisions": []}], False),
        ([{"decisions": [CANCEL]}, {"decisions": [{"type": "approve"}]}], False),
        ([], False),
        ([None], False),
    ],
)
def test_abandons_run(answers: list[object], exits: bool) -> None:
    assert abandons_run(answers) is exits


async def _blocked_conversation(db: AsyncSession) -> tuple[Any, UUID]:
    """My agent with a disabled required tool (blocked only by readiness) + an interrupt."""
    agent = await add_agent(db, owner=CALLER)
    tool = await add_tool(db, owner=CALLER)
    tool.enabled = False
    await link_tool(db, agent, tool, required=True)
    conversation_id = await add_conversation(db, agent, user=CALLER, last_activity=_now())
    db.add(
        ConversationRun(
            conversation_id=conversation_id,
            agent_id=agent.id,
            user_id=CALLER,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            source="chat",
            status="interrupted",
            interrupt_id="i-1",
            completed_at=_now().replace(tzinfo=None),
        )
    )
    await db.commit()
    return agent, conversation_id


@pytest.fixture
def passed_gate(test_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Stop with 418 at run allocation, immediately after the readiness gate."""

    async def stop(*_: Any, **__: Any) -> Any:
        raise AppError(code="gate_passed", message="gate passed", status=418)

    monkeypatch.setattr(ag_ui_accept_resume, "admit_chat_execution", stop)

    def install(agent: Any) -> None:
        service = enforce(monkeypatch, *runnable(agent, account=CALLER))
        test_app.dependency_overrides[get_authz] = lambda: service

    yield install
    test_app.dependency_overrides.pop(get_authz, None)


@pytest.mark.parametrize(("pending", "decision", "status"), GATED)
async def test_ag_ui_resume_respects_readiness_except_when_ending_a_turn(
    client: AsyncClient,
    db: AsyncSession,
    passed_gate: Any,
    monkeypatch: pytest.MonkeyPatch,
    pending: dict[str, Any],
    decision: dict[str, Any],
    status: int,
) -> None:
    agent, conversation_id = await _blocked_conversation(db)
    passed_gate(agent)
    if pending is REVIEW:
        parent = (
            await db.scalars(
                select(ConversationRun).where(ConversationRun.conversation_id == conversation_id)
            )
        ).one()
        await record_pending(db, parent, [PendingInterrupt("i-1", REVIEW, ())], origin=RunOrigin())
        await db.commit()
    stub_pending_checkpoint(monkeypatch, "i-1", pending)
    command = ag_ui_resume_input(conversation_id, {"decisions": [decision]}, "i-1")
    url = f"/api/conversations/{conversation_id}/ag-ui/runs"
    result = await client.post(url, json=command)
    assert result.status_code == status, result.text
    if status == 409:
        assert result.json()["error"]["code"] == "agent_not_ready"


@pytest.mark.parametrize(("pending", "decision", "status"), GATED)
async def test_direct_resume_respects_readiness_except_when_ending_a_turn(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    pending: dict[str, Any],
    decision: dict[str, Any],
    status: int,
) -> None:
    """The in-process resume (inbox, workflow) asks the same gate: a question answered with
    the text "cancel" continues the run, so a blocked agent still refuses it."""
    agent, conversation_id = await _blocked_conversation(db)
    await bind_request_authz(enforce(monkeypatch, *runnable(agent, account=CALLER)))

    async def tasks(*_: Any, **__: Any) -> list[Any]:
        return []

    async def stop(*_: Any, **__: Any) -> Any:
        raise AppError(code="gate_passed", message="gate passed", status=418)

    monkeypatch.setattr(conversation_resume_execution, "load_pending_interrupt_tasks", tasks)
    monkeypatch.setattr(
        conversation_resume_execution,
        "interrupts_from_tasks",
        lambda _tasks: [{"id": "i-1", "value": pending, "ns": []}],
    )
    monkeypatch.setattr(conversation_resume_execution, "apply_session_consent_decisions", stop)
    conversation = await db.get_one(Conversation, conversation_id)
    with pytest.raises(AppError) as stopped:
        await conversation_resume_execution.resume_conversation(
            conversation=conversation,
            params=InputRespondParams(interrupt_id="i-1", response={"decisions": [decision]}),
            request_id="resume-1",
            request=None,
            db=db,
            user=CurrentUser(id=CALLER, email="caller@test.dev", name="Caller"),
            context=unit_context(CALLER),
        )
    expected = "agent_not_ready" if status == 409 else "gate_passed"
    assert (stopped.value.code, stopped.value.status) == (expected, status)


def _now() -> datetime:
    return datetime.now(UTC)
