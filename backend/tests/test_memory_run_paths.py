"""Memory policy plan 15 (PR-A): which memory each execution path reads and writes.

API, channel and subagent runs see no personal memory and get no write tools; a schedule
reads only the owner's agent memory; an approval resume keeps its chain's origin path.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.memory_paths import allowed_scopes_for, memory_access, origin_run_path
from app.agent_runtime.runtime.memory_context import load_memory_context_in, memory_write_policy_in
from app.agent_runtime.runtime_config import AgentConfig
from app.exceptions import ConflictError
from app.models.agent_api import AgentApiRun
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.memory import UserMemorySettings
from app.models.organization import Organization, Tenant
from app.schemas.memory import MemoryRecordCreate
from app.services import memory_service
from app.services.memory_service import MemoryScope
from tests.authz.g03_support import (
    ag_ui_resume_input,
    auth_payload,
    seed_conversation,
    seed_native_interrupt,
)
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_memory_service import _seed_agent

USER_FACT = "user-global fact 4411"
AGENT_FACT = "agent-scoped fact 9927"


@pytest.mark.parametrize(
    ("path", "allowed", "expected"),
    [
        ("chat", "both", "both"),
        ("chat", "agent", "agent"),
        ("trigger", "both", "agent"),
        ("trigger", "user", None),
        ("api", "both", None),
        ("channel", "both", None),
        ("subagent", "both", None),
        ("unknown", "both", None),
    ],
)
def test_path_narrows_the_allowed_scopes(path: str, allowed: str, expected: str | None) -> None:
    assert allowed_scopes_for(path, allowed) == expected


@pytest.mark.parametrize(
    ("path", "writes", "mount"),
    [
        ("chat", True, True),
        ("trigger", True, False),
        ("api", False, False),
        ("channel", False, False),
        ("subagent", False, False),
        ("unknown", False, False),
    ],
)
def test_path_write_and_memo_mount(path: str, writes: bool, mount: bool) -> None:
    access = memory_access(path)
    assert (access.write_tools, access.memo_mount) == (writes, mount)


def _cfg(agent_id: uuid.UUID, path: str) -> AgentConfig:
    return AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key=None,
        base_url=None,
        system_prompt="Hi",
        tools_config=[],
        thread_id="thread-a",
        agent_id=str(agent_id),
        user_id=str(TEST_USER_ID),
        run_path=path,
    )


async def _seed_memories(db: AsyncSession) -> uuid.UUID:
    agent_id, _ = await _seed_agent(db)
    context = unit_context(TEST_USER_ID)
    seeds: tuple[tuple[MemoryScope, str], ...] = (("user", USER_FACT), ("agent", AGENT_FACT))
    for scope, text in seeds:
        await memory_service.create_memory_record(
            db,
            context=context,
            payload=MemoryRecordCreate(scope=scope, content=text, agent_id=agent_id),
        )
    return agent_id


@pytest.mark.parametrize(
    ("path", "user_seen", "agent_seen"),
    [
        ("chat", True, True),
        ("trigger", False, True),
        ("api", False, False),
        ("channel", False, False),
        ("subagent", False, False),
    ],
)
@pytest.mark.asyncio
async def test_recalled_memory_follows_the_path(
    db: AsyncSession, path: str, user_seen: bool, agent_seen: bool
) -> None:
    """PR-B2: memories reach a run through automatic recall, never the system prompt."""
    agent_id = await _seed_memories(db)
    conversation_id = await db.scalar(select(Conversation.id))
    assert conversation_id is not None
    run = _run(conversation_id, agent_id, path.upper())
    run.input_preview = "what is the fact 4411 and 9927"
    db.add(run)
    await db.commit()
    cfg = _cfg(agent_id, path)
    cfg.memory_run_id = str(run.id)
    prompt, briefs = await load_memory_context_in(cfg, db)
    block = cfg.memory_recall_block or ""
    assert (USER_FACT in block, AGENT_FACT in block) == (user_seen, agent_seen)
    assert USER_FACT not in prompt and AGENT_FACT not in prompt
    assert len(briefs) == int(user_seen) + int(agent_seen)
    reads = {(True, True): "both", (False, True): "agent"}.get((user_seen, agent_seen))
    assert cfg.memory_search_scopes == reads


@pytest.mark.parametrize(
    ("path", "trigger_mode", "expected"),
    [
        ("chat", False, "auto"),
        ("chat", True, "off"),
        ("trigger", False, "off"),
        ("api", True, "off"),
        ("api", False, "off"),
        ("subagent", False, "off"),
    ],
)
@pytest.mark.asyncio
async def test_write_policy_follows_the_path(
    db: AsyncSession, path: str, trigger_mode: bool, expected: str
) -> None:
    agent_id, _ = await _seed_agent(db)
    db.add(UserMemorySettings(user_id=TEST_USER_ID, memory_write_policy="auto"))
    await db.commit()
    policy = await memory_write_policy_in(_cfg(agent_id, path), db, is_trigger_mode=trigger_mode)
    assert policy == expected


def _run(
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    run_source: str | None,
    parent: ConversationRun | None = None,
) -> ConversationRun:
    return ConversationRun(
        id=uuid.uuid4(),
        conversation_id=conversation_id,
        agent_id=agent_id,
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        status="completed",
        source="resume" if parent is not None else "start",
        run_source=run_source,
        parent_run_id=parent.id if parent is not None else None,
    )


@pytest.mark.parametrize("origin", ["TRIGGER", "API", "CHAT", "CHANNEL", "WORKFLOW", "SUBAGENT"])
@pytest.mark.asyncio
async def test_a_resume_chain_keeps_its_origin_path(db: AsyncSession, origin: str) -> None:
    agent_id, conversation_id = await _seed_agent(db)
    root = _run(conversation_id, agent_id, origin)
    db.add(root)
    await db.flush()
    first = _run(conversation_id, agent_id, "CHAT", root)
    db.add(first)
    await db.flush()
    second = _run(conversation_id, agent_id, "CHAT", first)
    db.add(second)
    await db.commit()
    assert await origin_run_path(db, second) == origin.lower()


async def test_a_run_that_waited_for_a_hundred_approvals_keeps_its_origin_path(
    db: AsyncSession,
) -> None:
    agent_id, conversation_id = await _seed_agent(db)
    run = _run(conversation_id, agent_id, "TRIGGER")
    db.add(run)
    for _ in range(100):
        await db.flush()
        run = _run(conversation_id, agent_id, "CHAT", run)
        db.add(run)
    await db.commit()
    assert await origin_run_path(db, run) == "trigger"


@pytest.mark.asyncio
async def test_a_broken_chain_reads_as_no_personal_memory(db: AsyncSession) -> None:
    agent_id, conversation_id = await _seed_agent(db)
    orphan = _run(conversation_id, agent_id, "CHAT")
    orphan.parent_run_id = uuid.uuid4()
    assert await origin_run_path(db, orphan) == "channel"


@pytest.mark.parametrize("legacy", ["parent", "child", "both"])
async def test_runs_with_no_organization_inherit_the_same_conversation(
    db: AsyncSession, legacy: str
) -> None:
    agent_id, conversation_id = await _seed_agent(db)
    parent = _run(conversation_id, agent_id, None)
    child = _run(conversation_id, agent_id, "CHAT", parent)
    if legacy in {"parent", "both"}:
        parent.org_id, parent.tenant_id = None, None
    if legacy in {"child", "both"}:
        child.org_id, child.tenant_id = None, None
    db.add(parent)
    await db.flush()
    assert await origin_run_path(db, child) == "chat"


@pytest.mark.parametrize("wrong_scope", ["parent", "child"])
async def test_a_parent_pointer_for_the_same_user_cannot_cross_organizations(
    db: AsyncSession, wrong_scope: str
) -> None:
    agent_id, conversation_id = await _seed_agent(db)
    other = Organization(tenant_id=TEST_TENANT_ID, name="Other", slug="other")
    db.add(other)
    await db.flush()
    parent = _run(conversation_id, agent_id, None)
    child = _run(conversation_id, agent_id, "CHAT", parent)
    misplaced = parent if wrong_scope == "parent" else child
    misplaced.org_id = other.id
    db.add(parent)
    await db.flush()
    assert await origin_run_path(db, child) == "channel"
    if wrong_scope == "parent":
        with pytest.raises(ConflictError, match="execution source"):
            await origin_run_path(db, parent)


@pytest.mark.parametrize("kind", ["api", "trigger"])
@pytest.mark.parametrize("mismatch", ["tenant", "conversation"])
async def test_a_misbound_legacy_envelope_refuses_both_external_and_chat_paths(
    db: AsyncSession, kind: str, mismatch: str
) -> None:
    conversation = await seed_conversation(db)
    assert conversation.agent_id is not None
    run = _run(conversation.id, conversation.agent_id, None)
    db.add(run)
    await db.flush()
    other = await seed_conversation(db)
    other_tenant = Tenant(name="Other", slug="other", secrets_namespace="tenants/other")
    db.add(other_tenant)
    await db.flush()
    if kind == "api":
        envelope: AgentApiRun | AgentTriggerRun = AgentApiRun(
            public_id="legacy", deployment_public_id_snapshot="legacy", mode="background"
        )
    else:
        envelope = AgentTriggerRun(
            agent_id=run.agent_id, trigger_name_snapshot="legacy", input_message="test"
        )
    envelope.user_id = run.user_id
    envelope.conversation_run_id = run.id
    envelope.conversation_id = other.id if mismatch == "conversation" else conversation.id
    envelope.tenant_id = other_tenant.id if mismatch == "tenant" else conversation.tenant_id
    db.add(envelope)
    await db.flush()
    with pytest.raises(ConflictError, match="execution source"):
        await origin_run_path(db, run)


@pytest.mark.parametrize("operation", ["chat", "start", "edit", "regenerate", "resume"])
async def test_legacy_web_operations_with_null_attribution(
    db: AsyncSession, operation: str
) -> None:
    conversation = await seed_conversation(db)
    assert conversation.agent_id is not None
    run = _run(conversation.id, conversation.agent_id, None)
    run.source = operation
    assert await origin_run_path(db, run) == "chat"


@pytest.mark.parametrize(
    ("operation", "source", "conversation_source"),
    [
        ("future", None, "ui"),
        ("start", None, "room"),
        ("start", "", "ui"),
        ("start", "future", "ui"),
    ],
)
async def test_unrecognized_provenance_never_grants_chat(
    db: AsyncSession, operation: str, source: str | None, conversation_source: str
) -> None:
    conversation = await seed_conversation(db)
    conversation.source = conversation_source
    assert conversation.agent_id is not None
    run = _run(conversation.id, conversation.agent_id, source)
    run.source = operation
    await db.flush()
    with pytest.raises(ConflictError, match="execution source"):
        await origin_run_path(db, run)


async def test_ag_ui_refuses_unknown_provenance_before_accepting_or_dispatching_a_resume(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await seed_conversation(db)
    slot = await seed_native_interrupt(db, conversation, monkeypatch, auth_payload(1))
    await db.execute(
        update(ConversationRun)
        .where(ConversationRun.conversation_id == conversation.id)
        .values(run_source="FUTURE")
    )
    await db.commit()
    answer = {"decisions": [{"type": "respond", "message": "retry", "attempt": 1}]}
    wire = ag_ui_resume_input(conversation.id, answer, iid=slot)
    response = await client.post(f"/api/conversations/{conversation.id}/ag-ui/runs", json=wire)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "UNSUPPORTED_RUN_SOURCE"
    assert (
        await db.scalar(select(ConversationRun.id).where(ConversationRun.source == "resume"))
        is None
    )


@pytest.mark.parametrize(
    ("origin", "expected"), [("TRIGGER", "trigger"), ("API", "api"), (None, "chat")]
)
async def test_an_ag_ui_resume_runs_on_its_origin_path(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    detached_reader: list[str],
    origin: str | None,
    expected: str,
) -> None:
    conversation = await seed_conversation(db)
    slot = await seed_native_interrupt(db, conversation, monkeypatch, auth_payload(1))
    await db.execute(
        update(ConversationRun)
        .where(ConversationRun.conversation_id == conversation.id)
        .values(run_source=origin)
    )
    await db.commit()
    started: list[AgentConfig] = []

    async def capture(*, cfg: AgentConfig, **_kwargs: object) -> None:
        started.append(cfg)

    monkeypatch.setattr(
        "app.services.conversation_run_queue_worker.start_conversation_run", capture
    )
    answer = {"decisions": [{"type": "respond", "message": "retry", "attempt": 1}]}
    wire = ag_ui_resume_input(conversation.id, answer, iid=slot)
    result = await client.post(f"/api/conversations/{conversation.id}/ag-ui/runs", json=wire)

    assert result.status_code == 200, result.text
    assert detached_reader == [wire["runId"]]
    assert [cfg.run_path for cfg in started] == [expected]


@pytest.mark.asyncio
async def test_api_and_trigger_configs_carry_their_path() -> None:
    from types import SimpleNamespace

    from app.agent_runtime.trigger_agent_config import build_trigger_agent_config

    agent = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=TEST_USER_ID,
        name="A",
        model=SimpleNamespace(
            id=uuid.uuid4(),
            provider="openai",
            model_name="gpt-4o",
            cost_per_input_token=Decimal("0.000002"),
            cost_per_output_token=Decimal("0.000008"),
            base_url=None,
            context_window=None,
        ),
        model_params=None,
        middleware_configs=None,
        llm_credential=None,
    )
    identity = SimpleNamespace(
        credential_subject_user_id=TEST_USER_ID, identity_mode="fixed", runtime_name="agent_aa"
    )
    source = SimpleNamespace(
        agent=agent,
        identity=identity,
        api_key=None,
        context=unit_context(TEST_USER_ID),
        llm_credential_scope=None,
        effective_prompt="p",
        tools_config=[],
        thread_id="t",
        runtime_policy=AgentConfig.__dataclass_fields__["runtime_policy"].default,
        agent_skills=None,
        fallback_chain=None,
        access_plan=None,
        approval_policy="blocked",
        resolved_model_credential_id=str(uuid.uuid4()),
        schedule_stop=None,
    )
    config = build_trigger_agent_config(source)  # type: ignore[arg-type]
    assert config.run_path == "trigger"
    assert config.resolved_model_credential_id == source.resolved_model_credential_id
    assert config.stream_token_rates == (0.000002, 0.000008)


@pytest.mark.parametrize("mode", ["wait", "stream"])
@pytest.mark.asyncio
async def test_an_agent_api_config_runs_on_the_api_path(
    db: AsyncSession, tmp_path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from tests.authz import prepared_agent_api_testkit as apikit

    apikit.enable(monkeypatch)
    api = await apikit.seed_api_run(db, tmp_path, monkeypatch, mode=mode)
    assert api.execution.config.run_path == "api"
    assert await memory_write_policy_in(api.execution.config, db, is_trigger_mode=False) == "off"
