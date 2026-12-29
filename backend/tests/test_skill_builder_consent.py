"""HITL 세션 동의 + test_skill_draft 샌드박스 (M4, 스펙 AD-3/AD-4).

- ``scope:"session"`` 동의: 기록 + 표준 approve 변환(비표준 키가 미들웨어에
  도달하지 않음), finalize_skill 불가, requires_network 드래프트 불가
- 동의 후 resolve → interrupt 정책에서 제외 (1회차 카드 → 동의 → 2회차 무카드)
- ``test_skill_draft``: fabricated descriptor로 기존 샌드박스 정책 전체 상속
- 인터럽트 wire의 ``session_consent_eligible`` 플래그 주석
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.skill_builder.tools import build_skill_builder_tools
from app.config import settings
from app.dependencies import CurrentUser
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.skill_builder_session import SkillBuilderSession
from app.routers.conversation_agent_protocol_consent import (
    apply_session_consent_decisions,
)
from app.routers.session_consent_scope import SessionConsentPayload, SessionConsentTarget
from app.services import skill_draft_workspace as workspace
from app.services.conversation_pending_interrupts import ThreadInterrupt
from app.services.skill_builder_mutation_scope import SkillBuilderMutationTarget
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID, TestSession, seed_agent
from tests.test_skill_sandbox import FakeSandbox
from tests.test_skill_sandbox import fake as sandbox_runner  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _tmp_data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "data_root", str(tmp_path))


_VALID_SKILL_MD = (
    "---\n"
    "name: notes\n"
    'description: "Use when summarizing meeting notes into action items with owners."\n'
    "---\n\n"
    "Use when summarizing meeting notes.\n"
)

_NETWORK_MOLDY_YAML = "execution_profile:\n  requires_network: true\n"


async def _make_session(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID | None = None,
    requires_network: bool = False,
) -> SkillBuilderSession:
    await ensure_unit_scope(db, CurrentUser(id=TEST_USER_ID, email="test@test.com", name="Test"))
    if conversation_id is not None and await db.get(Conversation, conversation_id) is None:
        _, _, agent = await seed_agent(db)
        db.add(
            Conversation(
                id=conversation_id,
                agent_id=agent.id,
                user_id=TEST_USER_ID,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                agent_name_snapshot=agent.name,
                last_activity_at=datetime.now(UTC),
            )
        )
        await db.flush()
    session = SkillBuilderSession(
        user_id=TEST_USER_ID,
        user_request="회의록 스킬",
        status="active",
        conversation_id=conversation_id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(session)
    await db.flush()
    path = workspace.create_workspace(session.id)
    root = workspace.resolve_workspace_dir(path)
    (root / "SKILL.md").write_text(_VALID_SKILL_MD, encoding="utf-8")
    if requires_network:
        (root / "agents").mkdir(exist_ok=True)
        (root / "agents" / "moldy.yaml").write_text(_NETWORK_MOLDY_YAML, encoding="utf-8")
    session.draft_workspace_path = path
    await db.commit()
    return session


def _resume(decisions: list[dict[str, object]]):
    from app.services.conversation_resume_validation import (
        ResumePayload,
        SubmittedInterruptResponse,
    )

    response = {"decisions": decisions}
    return ResumePayload(
        input_payload={"int-1": response},
        interrupt_id="int-1",
        submitted=(
            SubmittedInterruptResponse(interrupt_id="int-1", namespace=(), response=response),
        ),
    )


def _pending(action_names: list[str]) -> list[ThreadInterrupt]:
    return [
        {
            "id": "int-1",
            "ns": [],
            "value": {
                "action_requests": [
                    {"name": name, "args": {"command": "python scripts/x.py"}}
                    for name in action_names
                ],
                "review_configs": [
                    {"action_name": name, "allowed_decisions": ["approve", "reject"]}
                    for name in action_names
                ],
            },
        }
    ]


async def test_consent_recorded_and_scope_stripped(db: AsyncSession) -> None:
    conversation_id = uuid.uuid4()
    session = await _make_session(db, conversation_id=conversation_id)
    decision: dict[str, object] = {"type": "approve", "scope": "session"}
    resume = _resume([decision])

    recorded = await apply_session_consent_decisions(
        db,
        SessionConsentTarget(conversation_id, unit_context(TEST_USER_ID)),
        SessionConsentPayload(resume, _pending(["test_skill_draft"])),
    )

    assert recorded == ["test_skill_draft"]
    assert "scope" not in decision
    assert decision == {"type": "approve"}

    await db.refresh(session)
    assert session.tool_consents is not None
    consent = session.tool_consents["test_skill_draft"]
    assert isinstance(consent, dict)
    assert consent["scope"] == "session"


async def test_consent_not_recorded_for_finalize_skill(db: AsyncSession) -> None:
    """finalize_skill은 항상 승인 카드 — scope는 벗기되 기록하지 않는다."""

    conversation_id = uuid.uuid4()
    session = await _make_session(db, conversation_id=conversation_id)
    decision: dict[str, object] = {"type": "approve", "scope": "session"}

    recorded = await apply_session_consent_decisions(
        db,
        SessionConsentTarget(conversation_id, unit_context(TEST_USER_ID)),
        SessionConsentPayload(_resume([decision]), _pending(["finalize_skill"])),
    )

    assert recorded == []
    assert "scope" not in decision
    await db.refresh(session)
    assert not session.tool_consents


async def test_consent_not_recorded_for_network_draft(db: AsyncSession) -> None:
    """requires_network 드래프트는 세션 동의 불가 (AD-4 경계) — 매번 카드."""

    conversation_id = uuid.uuid4()
    session = await _make_session(db, conversation_id=conversation_id, requires_network=True)
    decision: dict[str, object] = {"type": "approve", "scope": "session"}

    recorded = await apply_session_consent_decisions(
        db,
        SessionConsentTarget(conversation_id, unit_context(TEST_USER_ID)),
        SessionConsentPayload(_resume([decision]), _pending(["test_skill_draft"])),
    )

    assert recorded == []
    assert "scope" not in decision
    await db.refresh(session)
    assert not session.tool_consents


async def test_consent_ignores_reject_decisions(db: AsyncSession) -> None:
    conversation_id = uuid.uuid4()
    await _make_session(db, conversation_id=conversation_id)
    decision: dict[str, object] = {"type": "reject", "scope": "session"}

    recorded = await apply_session_consent_decisions(
        db,
        SessionConsentTarget(conversation_id, unit_context(TEST_USER_ID)),
        SessionConsentPayload(_resume([decision]), _pending(["test_skill_draft"])),
    )

    assert recorded == []
    assert "scope" not in decision


async def _builder_cfg(session_id: uuid.UUID, **overrides: object) -> AgentConfig:
    defaults: dict[str, object] = {
        "provider": "openai",
        "model_name": "gpt-5.4",
        "api_key": "sk-test",
        "base_url": None,
        "system_prompt": "placeholder",
        "tools_config": [],
        "thread_id": "thread-consent",
        "agent_id": str(uuid.uuid4()),
        "user_id": str(TEST_USER_ID),
        "runtime_profile": "skill_builder",
        "skill_builder_session_id": str(session_id),
        "draft_workspace_path": f"skill-drafts/{session_id}",
    }
    defaults.update(overrides)
    return AgentConfig(org_context=unit_context(TEST_USER_ID), **defaults)  # type: ignore[arg-type]


async def test_interrupt_policy_includes_sandbox_until_consented() -> None:
    from app.agent_runtime import runtime_component_builder as rcb

    session_id = uuid.uuid4()
    cfg = await _builder_cfg(session_id)

    with patch(
        "app.agent_runtime.runtime_preparation_skill_builder.graph_model", return_value=MagicMock()
    ):
        components = await rcb._prepare_runtime_components(
            cfg,
            is_trigger_mode=False,
            include_ask_user=True,
            include_agent_memory_file=True,
        )

    interrupt_on = components.interrupt_on or {}
    assert interrupt_on["test_skill_draft"] == {"allowed_decisions": ["approve", "reject"]}
    assert "write_file" not in interrupt_on
    assert "edit_file" not in interrupt_on


async def test_interrupt_policy_excludes_consented_sandbox() -> None:
    from app.agent_runtime import runtime_component_builder as rcb

    session_id = uuid.uuid4()
    cfg = await _builder_cfg(session_id, skill_builder_consented_tools=["test_skill_draft"])

    with patch(
        "app.agent_runtime.runtime_preparation_skill_builder.graph_model", return_value=MagicMock()
    ):
        components = await rcb._prepare_runtime_components(
            cfg,
            is_trigger_mode=False,
            include_ask_user=True,
            include_agent_memory_file=True,
        )

    interrupt_on = components.interrupt_on or {}
    assert "test_skill_draft" not in interrupt_on
    assert "ask_user" in interrupt_on


async def test_resolve_threads_consent_and_offer(client, db: AsyncSession) -> None:
    from app.dependencies import CurrentUser
    from app.services import skill_builder_service
    from app.services.conversation_stream_service import resolve_agent_context
    from tests.skill_builder_test_helpers import configure_system_llm

    await configure_system_llm(db)
    start = await client.post(
        "/api/skill-builder", json={"mode": "create", "user_request": "회의록"}
    )
    body = start.json()
    user = CurrentUser(id=TEST_USER_ID, email="test@test.com", name="Test User", is_super_user=True)
    conversation_id = uuid.UUID(body["conversation_id"])

    before = await resolve_agent_context(
        db, conversation_id, user, context=unit_context(TEST_USER_ID)
    )
    assert before.skill_builder_consented_tools is None
    assert before.skill_builder_consent_offer_tools == ["test_skill_draft"]

    session = await skill_builder_service.get_session(
        db, uuid.UUID(body["id"]), unit_context(TEST_USER_ID)
    )
    assert session is not None
    await skill_builder_service.record_tool_consents(
        db, SkillBuilderMutationTarget(session.id, unit_context(TEST_USER_ID)), ["test_skill_draft"]
    )
    await db.commit()

    after = await resolve_agent_context(
        db, conversation_id, user, context=unit_context(TEST_USER_ID)
    )
    assert after.skill_builder_consented_tools == ["test_skill_draft"]
    assert after.skill_builder_consent_offer_tools is None


async def test_annotate_session_consent_eligibility_marks_matching_configs() -> None:
    from app.agent_runtime.langgraph_streaming import (
        _annotate_session_consent_eligibility,
    )

    event = {
        "data": {
            "interrupt_id": "int-1",
            "payload": {
                "action_requests": [
                    {"name": "test_skill_draft", "args": {"command": "python x.py"}}
                ],
                "review_configs": [
                    {"action_name": "test_skill_draft", "allowed_decisions": ["approve", "reject"]},
                    {"action_name": "finalize_skill", "allowed_decisions": ["approve", "reject"]},
                ],
            },
        }
    }

    _annotate_session_consent_eligibility(event, ["test_skill_draft"])  # type: ignore[arg-type]

    configs = event["data"]["payload"]["review_configs"]
    assert configs[0]["session_consent_eligible"] is True
    assert "session_consent_eligible" not in configs[1]


def _sandbox_tools(session: SkillBuilderSession):
    return build_skill_builder_tools(
        session_id=str(session.id),
        workspace_path=session.draft_workspace_path or "",
        session_factory=TestSession,
        context=unit_context(TEST_USER_ID),
        agent_id=None,
        credential_subject_user_id=str(TEST_USER_ID),
        include_runtime_tools=True,
    )


@pytest.fixture
def draft_sandbox(request: pytest.FixtureRequest) -> FakeSandbox:
    """Exercise the sandbox payload in local Docker when available."""
    import asyncio
    import os
    import re
    import subprocess

    runner: FakeSandbox = request.getfixturevalue("sandbox_runner")
    original = runner.commands.run

    async def run(command, opts=None):
        if not command.startswith(("mkdir", "find")):
            assert "scripts/hello.py" in command
            body = runner.written["/workspace/skill/scripts/hello.py"]
            assert body == f"print('{runner.run_stdout}')\n".encode()
            if image := os.environ.get("D_SCAN_IMAGE"):
                assert re.fullmatch(r"sha256:[0-9a-f]{64}", image)
                result = await asyncio.to_thread(
                    subprocess.run,
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--pull=never",
                        "-i",
                        "--read-only",
                        "--network=none",
                        "--cap-drop=ALL",
                        "--user=65534:65534",
                        "--entrypoint=python",
                        image,
                        "-I",
                        "-",
                    ],
                    input=body,
                    capture_output=True,
                    timeout=20,
                    check=True,
                )
                runner.run_stdout = result.stdout.decode().strip()
        return await original(command, opts)

    runner.commands.run = run
    return runner


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_test_skill_draft_runs_draft_script_in_sandbox(
    db: AsyncSession, tmp_path: Path, draft_sandbox: FakeSandbox
) -> None:
    draft_sandbox.run_stdout = "HELLO_FROM_DRAFT"
    session = await _make_session(db)
    root = workspace.resolve_workspace_dir(session.draft_workspace_path or "")
    (root / "scripts").mkdir()
    (root / "scripts" / "hello.py").write_text("print('HELLO_FROM_DRAFT')\n", encoding="utf-8")

    tools = _sandbox_tools(session)
    tool = next(t for t in tools if t.name == "test_skill_draft")
    result = await tool.ainvoke({"command": "python scripts/hello.py"})

    assert "HELLO_FROM_DRAFT" in result
    assert (
        draft_sandbox.written["/workspace/skill/scripts/hello.py"] == b"print('HELLO_FROM_DRAFT')\n"
    )
    assert "scripts/hello.py" in draft_sandbox.user_command[0]
    assert draft_sandbox.killed and draft_sandbox.closed
    mounted = tmp_path / "runtime" / f"skill-draft-{session.id}" / "skills" / "notes"
    assert (mounted / "scripts" / "hello.py").is_file()


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_test_skill_draft_inherits_interpreter_allowlist(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """기존 subprocess 정책 무변경 상속 (§6-6) — 비허용 인터프리터 거부."""

    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)
    session = await _make_session(db)
    tools = _sandbox_tools(session)
    tool = next(t for t in tools if t.name == "test_skill_draft")

    result = await tool.ainvoke({"command": "rm -rf /"})

    assert result.startswith("Error")
    event = (
        await db.scalars(
            select(AuditEvent).filter_by(
                action="skill_security.sandbox_denied", run_id=str(session.id)
            )
        )
    ).one()
    assert event.reason_code == "unsupported_executable"
    assert event.outcome == "denied"


async def test_test_skill_draft_carries_code_execution_risk(db: AsyncSession) -> None:
    from app.tools.risk import get_tool_risk

    session = await _make_session(db)
    tools = _sandbox_tools(session)
    tool = next(t for t in tools if t.name == "test_skill_draft")

    risk = get_tool_risk(tool)
    assert risk.risk_level.value == "code_execution"
    assert list(risk.allowed_decisions) == ["approve", "reject"]
    assert risk.trigger_safe is False


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_test_skill_draft_fails_closed_on_intraturn_network_flip(
    db: AsyncSession,
    draft_sandbox: FakeSandbox,
) -> None:
    """R2 회귀: 세션 동의는 run 시작 시 non-network 드래프트에만 적용되는데,
    같은 턴에서 에이전트가 agents/moldy.yaml에 requires_network를 추가하면
    승인 카드 없이 네트워크 샌드박스가 열린다 — 도구가 실행 시점 프로필을
    재검증해 fail-closed로 거부해야 한다."""

    session = await _make_session(db)
    root = workspace.resolve_workspace_dir(session.draft_workspace_path or "")
    (root / "scripts").mkdir()
    (root / "scripts" / "hello.py").write_text("print('X')\n", encoding="utf-8")
    (root / "agents").mkdir(exist_ok=True)
    (root / "agents" / "moldy.yaml").write_text(_NETWORK_MOLDY_YAML, encoding="utf-8")

    tools = build_skill_builder_tools(
        session_id=str(session.id),
        workspace_path=session.draft_workspace_path or "",
        session_factory=TestSession,
        context=unit_context(TEST_USER_ID),
        agent_id=None,
        credential_subject_user_id=str(TEST_USER_ID),
        include_runtime_tools=True,
        consented_tools=["test_skill_draft"],
    )
    tool = next(t for t in tools if t.name == "test_skill_draft")

    result = await tool.ainvoke({"command": "python scripts/hello.py"})

    assert result.startswith("Error")
    assert "network" in result
    assert not draft_sandbox.commands_seen
    draft_sandbox.run_stdout = "X"
    tools_no_consent = _sandbox_tools(session)
    tool_no_consent = next(t for t in tools_no_consent if t.name == "test_skill_draft")
    ok = await tool_no_consent.ainvoke({"command": "python scripts/hello.py"})
    assert "X" in ok
    assert draft_sandbox.killed and draft_sandbox.closed
