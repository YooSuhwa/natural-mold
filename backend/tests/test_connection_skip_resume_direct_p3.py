"""Tool connection card, step 1-1, resume scope on the direct resume (``resume_conversation``).

A resume continues calls planned with its first run's tools. On the in-process path
(API execution, no prepared lease):

* an optional tool the first run already started without, still unconnected, stays out:
  the resume starts without it;
* an optional tool the first run had, now unconnected, fails the resume with
  ``credential_binding_required`` as before instead of silently disappearing.

Tool resolution is real (planner, credential resolver, ``build_tools_config``, the resume
scope); only the LLM key lookup and the execution start are stubbed.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.tool import AgentToolLink, Tool
from app.schemas.conversation_resume import InputRespondParams
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services import conversation_stream_service as stream_service
from app.services.conversation_resume_execution import resume_conversation
from app.services.conversation_run_creation import create_run
from app.services.conversation_runtime_policy import ensure_conversation_runtime_policy
from tests.authz.g03_support import (
    approval_payload,
    resume_runs,
    seed_conversation,
    seed_interrupted,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID

INTERRUPT = "stored-approval"
DECISIONS = {"decisions": [{"type": "approve"}, {"type": "approve"}]}


@pytest.fixture(autouse=True)
def _card_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    # The in-process path: the resume starts here, not on a run worker or a lease.
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)

    async def llm_key(*_a: object, **_k: object) -> str:
        return "sk-fixture"

    monkeypatch.setattr(stream_service, "resolve_llm_api_key_for_agent", llm_key)


def _ids(configs: list[dict[str, Any]]) -> set[str]:
    return {str(config.get("tool_id")) for config in configs}


def _user() -> CurrentUser:
    return CurrentUser(id=TEST_USER_ID, email="test@test.com", name="Test")


async def _tools(db: AsyncSession, agent: Agent, context: OrgContext) -> tuple[Tool, Tool]:
    """A required tool that needs no connection (every run keeps it) and an optional
    per-user tool the caller never connected, both the caller's own."""

    def tool(name: str) -> Tool:
        return Tool(
            user_id=context.user_id,
            org_id=context.org_id,
            tenant_id=context.tenant_id,
            definition_key="http_request",
            name=name,
            parameters={},
        )

    kept, optional = tool("kept_lookup"), tool("optional_search")
    optional.credential_mode, optional.credential_definition_key = "per_user", "http_bearer"
    db.add_all((kept, optional))
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=kept.id, required=True))
    db.add(AgentToolLink(agent_id=agent.id, tool_id=optional.id))
    await db.commit()
    return kept, optional


async def _first_run_left_out(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext
) -> list[dict[str, Any]]:
    """What a first start of this conversation leaves out (real resolution, no scope)."""
    cfg = await stream_service.resolve_agent_context(db, conversation_id, _user(), context=context)
    return list(cfg.connection_skipped)


@dataclass
class Interrupted:
    conversation: Conversation
    first_id: uuid.UUID
    kept: Tool
    optional: Tool


async def _interrupted(db: AsyncSession, *, first_left_out: bool) -> Interrupted:
    """A conversation with a kept and an optional unconnected tool whose first run stopped
    for approval. Its start left the optional tool out (``first_left_out``) or had every
    tool; the run keeps what it left out."""
    context = unit_context(TEST_USER_ID)
    conversation = await seed_conversation(db)
    agent = await db.get_one(Agent, conversation.agent_id)
    kept, optional = await _tools(db, agent, context)
    # The first start fixes the conversation's runtime policy before resolving its tools.
    await ensure_conversation_runtime_policy(db, ConversationPolicyTarget(conversation.id, context))
    await db.commit()
    left_out = await _first_run_left_out(db, conversation.id, context)
    assert requirements.resources_of(left_out) == {("tool", str(optional.id))}
    first_id = await seed_interrupted(db, conversation, approval_payload(), iid=INTERRUPT)
    first = await db.get_one(ConversationRun, first_id)
    first.metadata_json = {requirements.SKIPPED_KEY: left_out if first_left_out else []}
    await db.commit()
    return Interrupted(conversation, first_id, kept, optional)


def _start_recorder() -> tuple[list[dict[str, Any]], Any]:
    """The execution start: records what the resume hands it, runs nothing."""
    started: list[dict[str, Any]] = []

    async def start(**kwargs: Any) -> None:
        started.append(kwargs)

    return started, start


async def _resume(db: AsyncSession, conversation: Conversation, start: Any) -> uuid.UUID:
    return await resume_conversation(
        conversation=conversation,
        params=InputRespondParams(interrupt_id=INTERRUPT, response=DECISIONS),
        request_id="resume-direct",
        request=None,
        db=db,
        user=_user(),
        context=unit_context(TEST_USER_ID),
        start_run=start,
    )


async def test_a_direct_resume_stays_without_what_its_first_run_left_out(
    db: AsyncSession,
) -> None:
    case = await _interrupted(db, first_left_out=True)
    started, start = _start_recorder()

    run_id = await _resume(db, case.conversation, start)

    [handed] = started
    assert handed["run_id"] == run_id and handed["moldy_source"] == "resume"
    assert _ids(handed["cfg"].tools_config) == {str(case.kept.id)}
    assert requirements.resources_of(handed["cfg"].connection_skipped) == {
        ("tool", str(case.optional.id))
    }
    [resumed] = await resume_runs(db, case.conversation)
    assert resumed.id == run_id and resumed.parent_run_id == case.first_id
    assert resumed.status != "failed" and resumed.error_code is None


async def test_a_direct_resume_fails_when_a_tool_its_first_run_had_lost_its_connection(
    db: AsyncSession,
) -> None:
    case = await _interrupted(db, first_left_out=False)
    started, start = _start_recorder()

    with pytest.raises(AppError) as failed:
        await _resume(db, case.conversation, start)

    assert failed.value.code == "credential_binding_required"
    # The refusal names the optional tool, not the kept one.
    assert failed.value.details is not None
    assert failed.value.details["resources"] == [
        {"resource_type": "tool", "resource_id": str(case.optional.id), "reason": "missing"}
    ]
    # No execution starts: nothing handed to the start, no resume run accepted.
    assert started == []
    assert await resume_runs(db, case.conversation) == []
    first = await db.scalar(select(ConversationRun).where(ConversationRun.id == case.first_id))
    assert first is not None and first.status == "interrupted"


async def test_a_second_resume_is_strict_about_a_tool_the_first_resume_had(
    db: AsyncSession,
) -> None:
    """The chain's first run left the tool out; a resume then had it (connected from the
    card) and stopped again with a call to it. When the connection breaks before that call
    is approved, the next resume fails instead of dropping the tool under the call."""
    case = await _interrupted(db, first_left_out=False)
    interrupted = await db.get_one(ConversationRun, case.first_id)
    assert interrupted.agent_id is not None
    origin = await create_run(
        db,
        conversation_id=case.conversation.id,
        agent_id=interrupted.agent_id,
        context=unit_context(TEST_USER_ID),
        source="chat",
        input_preview="q",
    )
    origin.status, origin.is_active = "completed", False
    origin.metadata_json = {
        requirements.SKIPPED_KEY: await _first_run_left_out(
            db, case.conversation.id, unit_context(TEST_USER_ID)
        )
    }
    interrupted.source, interrupted.parent_run_id = "resume", origin.id
    await db.commit()
    started, start = _start_recorder()

    with pytest.raises(AppError) as failed:
        await _resume(db, case.conversation, start)

    assert failed.value.code == "credential_binding_required"
    assert started == []


async def test_a_resume_keeps_out_what_its_run_left_out_with_the_flag_turned_off(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Turning the card off (a rollback) does not break resumes of runs that already left
    a tool out: their planned calls never had it."""
    case = await _interrupted(db, first_left_out=True)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    started, start = _start_recorder()

    await _resume(db, case.conversation, start)

    [handed] = started
    assert _ids(handed["cfg"].tools_config) == {str(case.kept.id)}
