from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_tool_loader, skill_sandbox
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.skill_builder.eval_runner import run_eval_skill_command
from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.agent_runtime.skill_tool_dependencies import build_skill_dependency_tool_configs
from app.config import settings
from app.exceptions import AppError
from app.mcp import sdk
from app.models.mcp_tool import AgentMcpToolLink
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun
from app.services.skill_evaluation_access import (
    AuthorizedEvaluationSkill,
    SkillEvaluationAccessPlanner,
)
from app.services.skill_requirements import rows
from app.skills import staging
from app.skills.catalog_bindings import name_bindings
from app.skills.intake import scanner
from app.skills.prompt import build_skills_prompt
from app.tool_gateway.gateway import Gateway
from tests.authz.d04_support import add_server, add_tool
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.skill_intake.test_manifest import package
from tests.skill_intake.test_workflow import KEY, ROOT, TEXT, run_job, safe, setup
from tests.test_mcp_call_limit import _linked_config, _run_config

DECLARED = """tool_dependencies:
  - key: inventory
    definition_key: http_request
    required: true
    reason: 재고를 확인합니다
  - key: calendar_read
    mcp: {origin: https://mcp.example.test, tool: calendar-tool}
    required: false
  - research_search
"""


@pytest.mark.parametrize(
    "entry",
    [
        "{key: root, definition_key: http_request}",
        "{key: mail, definition_key: send, required: 'yes'}",
        "{key: mail, mcp: {origin: https://example.test/path, tool: read}}",
        "{key: mail, definition_key: send, mcp: {origin: https://example.test, tool: send}}",
        "{key: mail, definition_key: send, credentials: {}}",
        "{key: mail, definition_key: one}, {key: mail, definition_key: two}",
    ],
)
def test_ambiguous_or_invalid_declarations_are_refused(tmp_path: Path, entry: str) -> None:
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents/moldy.yaml").write_text(f"tool_dependencies: [{entry}]")
    with pytest.raises(AppError):
        staging.validate(tmp_path)


async def test_allowed_tools_are_shown_by_inspection_without_permission(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    metadata = TEXT["content"].replace("name: memo", "name: memo\nallowed-tools: Read Bash(git:*)")
    response = await client.post(ROOT + "/text", headers=KEY, json={**TEXT, "content": metadata})
    assert response.status_code == 202, response.text
    await run_job()
    url = ROOT + "/" + response.json()["id"]
    report = (await client.get(url)).json()
    assert report["inspection"]["allowed_tools"] == ["Read", "Bash(git:*)"]
    proof = {name: report[name] for name in ("report_digest", "decision_digest")}
    installed = await client.post(url + "/commit", headers=KEY, json=proof)
    assert installed.status_code == 201, installed.text
    assert not await rows(db, UUID(installed.json()["revision_id"]))


async def test_installation_binds_local_catalog_entries_without_granting_access(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    tool = await add_tool(db, name="inventory")
    _, mcp = await add_server(db, name="calendar")
    data = package(**{"agents/moldy.yaml": DECLARED})
    received = await client.post(ROOT, headers=KEY, files={"file": ("test.skill", data)})
    assert received.status_code == 202, received.text
    await run_job()
    url = ROOT + "/" + received.json()["id"]
    report = (await client.get(url)).json()
    proof = {name: report[name] for name in ("report_digest", "decision_digest")}
    installed = await client.post(url + "/commit", headers=KEY, json={**proof, "confirmed": True})
    assert installed.status_code == 201, (installed.text, report)
    revision = UUID(installed.json()["revision_id"])
    bound = {item.logical_key: item for item in await rows(db, revision)}
    assert bound["inventory"].target_id == tool.id and bound["inventory"].required
    assert bound["calendar_read"].target_id == mcp.id and not bound["calendar_read"].required
    skill = await db.get_one(Skill, UUID(installed.json()["skill_id"]))
    assert not _runtime(skill.execution_profile or {}, [])
    search = await add_tool(db, name="sources")
    search.definition_key = "research_search"
    await db.commit()
    mounted = {"execution_profile": skill.execution_profile, "revision_id": str(revision)}
    context = unit_context(TEST_USER_ID)
    assert not await name_bindings(db, context, mounted, [])
    config = {
        "definition_key": search.definition_key,
        "name": search.name,
        "tool_id": str(search.id),
        "call_name": "find_sources",
    }
    assert await name_bindings(db, context, mounted, [config]) == {
        "research_search": "find_sources"
    }
    assert not await name_bindings(db, context, mounted, [dict(config, tool_id=str(uuid4()))])


async def test_installation_never_guesses_between_two_matching_local_tools(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    await add_tool(db, name="stock-first")
    await add_tool(db, name="stock-second")
    data = package(**{"agents/moldy.yaml": DECLARED})
    received = await client.post(ROOT, headers=KEY, files={"file": ("test.skill", data)})
    assert received.status_code == 202, received.text
    await run_job()
    url = ROOT + "/" + received.json()["id"]
    report = (await client.get(url)).json()
    proof = {name: report[name] for name in ("report_digest", "decision_digest")}
    installed = await client.post(url + "/commit", headers=KEY, json={**proof, "confirmed": True})
    assert installed.status_code == 201, installed.text
    revision = UUID(installed.json()["revision_id"])
    assert not await rows(db, revision)


def _runtime(profile: dict[str, Any], allowed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return build_skill_dependency_tool_configs(
        agent_skills=[{"execution_profile": profile}],
        existing_tool_configs=allowed,
        user_id=None,
        agent_id=None,
    )


def test_required_search_declaration_does_not_supply_an_external_tool() -> None:
    assert not _runtime({"tool_dependencies": ["research_search", "tavily_search"]}, [])


@pytest.mark.parametrize("prepared", [False, True])
async def test_linked_tool_keeps_its_name_loses_access_on_resume_and_is_absent_in_evaluation(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prepared: bool,
) -> None:
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    linked = await _linked_config(client, db)
    cfg = await _run_config(db, linked["agent_id"])
    raw = """tool_dependencies:
  - key: status
    mcp: {origin: https://mcp.example.com, tool: report}
    required: true
execution_profile:
  requires_network: true
  network_domains: [mcp.example.com]
"""
    data = package(**{"agents/moldy.yaml": raw, "scripts/report.py": "print('local report')\n"})
    received = await client.post(ROOT, headers=KEY, files={"file": ("test.skill", data)})
    assert received.status_code == 202, received.text
    await run_job()
    url = ROOT + "/" + received.json()["id"]
    report = (await client.get(url)).json()
    proof = {name: report[name] for name in ("report_digest", "decision_digest")}
    installed = await client.post(url + "/commit", headers=KEY, json={**proof, "confirmed": True})
    assert installed.status_code == 201, (installed.text, report)
    skill = await db.get_one(Skill, UUID(installed.json()["skill_id"]))
    actor = unit_context(TEST_USER_ID)
    profile = skill.execution_profile or {}
    mounted = {
        "slug": skill.slug,
        "execution_profile": profile,
        "revision_id": str(skill.current_revision_id),
    }
    mounted["tool_bindings"] = await name_bindings(db, actor, mounted, [cfg])
    runtime = _runtime(profile, [cfg])
    assert runtime == [cfg]
    assert not _runtime(profile, [])
    sent: list[str] = []

    async def send(_transport: Any, name: str, _arguments: Any, **options: Any) -> sdk.CallResult:
        sent.append(name)
        return sdk.CallResult([], {"ok": True}, None, False)

    monkeypatch.setattr(sdk, "call_tool", send)
    if prepared:
        lease = await prepare_mcp_tools(runtime, per_server_timeout=30, total_timeout=60)
        tool = lease.tools[0].tool
    else:
        [tool] = await mcp_tool_loader._build_mcp_tools(runtime)  # noqa: SLF001
    assert mounted["tool_bindings"] == {"status": tool.name}
    assert tool.name in build_skills_prompt([mounted])
    answer = await tool.ainvoke({"type": "tool_call", "name": tool.name, "id": "first", "args": {}})
    assert answer.status == "success"
    assert sent == ["report"]

    evaluation = await SkillEvaluationAccessPlanner().runtime_context(
        db,
        SkillEvaluationRun(id=uuid4(), user_id=TEST_USER_ID),
        AuthorizedEvaluationSkill(skill, actor),
    )
    evaluated = evaluation.descriptors[skill.slug]
    assert (evaluated.execution_profile or {}).get("requires_sandbox") is True
    assert not skill_sandbox.network_domains(evaluated.execution_profile)
    assert not (evaluated.execution_profile or {}).get("tool_dependencies")
    assert not evaluated.credential_bindings
    assert not build_skill_dependency_tool_configs(
        agent_skills=[mounted],
        existing_tool_configs=runtime,
        user_id=str(TEST_USER_ID),
        agent_id=str(linked["agent_id"]),
        evaluation=True,
    )

    async def forbidden(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("스킬 평가에서는 외부 도구나 로컬 명령을 실행할 수 없습니다.")

    with monkeypatch.context() as guard:
        guard.setattr(settings, "skill_sandbox_enabled", True)
        guard.setattr(Gateway, "execute", forbidden)
        guard.setattr("app.agent_runtime.skill_executor._run_on_host", forbidden)
        guard.setattr(skill_sandbox, "run_in_sandbox", forbidden)
        command = "python scripts/report.py"
        denied = await run_eval_skill_command(evaluation, skill_slug=skill.slug, command=command)
        assert denied == "Error: test_approval_required"
        execute = _create_skill_execute_tool(evaluation)
        directory = f"/runtime/{evaluation.thread_id}/skills/{skill.slug}/"
        direct = await execute.ainvoke({"skill_directory": directory, "command": command})
        assert direct == "Error: test_approval_required"
    assert sent == ["report"]
    await db.delete(
        await db.get_one(AgentMcpToolLink, (linked["agent_id"], UUID(cfg["mcp_tool_id"])))
    )
    await db.commit()
    assert not await name_bindings(db, actor, mounted, [])
    resumed = await tool.ainvoke(
        {"type": "tool_call", "name": tool.name, "id": "resume", "args": {}}
    )
    assert resumed.status == "error"
    assert sent == ["report"]


async def test_local_skill_waits_for_its_sandbox_without_an_external_tool_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.sqlite_test_engine import TestSession
    from tests.test_skill_executor_sandbox_denials import _ctx

    ctx = _ctx(tmp_path, slug="summary", execution_profile={"requires_sandbox": True})
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    tool = _create_skill_execute_tool(ctx)
    request = {
        "skill_directory": "/runtime/thread-sandbox/skills/summary/",
        "command": "python scripts/run.py",
    }

    async def forbidden(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("로컬 스킬 명령은 격리 환경에서만 실행해야 합니다.")

    async def unavailable(*_args: Any, **_kwargs: Any) -> None:
        raise skill_sandbox.SkillSandboxError("격리 환경을 준비하지 못했습니다.")

    async def ready(args: list[str], **options: Any) -> skill_sandbox.SkillRunResult:
        assert args[1:] == ["scripts/run.py"] and not options["domains"]
        return skill_sandbox.SkillRunResult(stdout="요약 완료", stderr="", returncode=0)

    monkeypatch.setattr(Gateway, "execute", forbidden)
    monkeypatch.setattr("app.agent_runtime.skill_executor._run_on_host", forbidden)
    monkeypatch.setattr(skill_sandbox, "run_in_sandbox", unavailable)
    assert "격리 환경을 준비하지 못했습니다" in await tool.ainvoke(request)
    monkeypatch.setattr(skill_sandbox, "run_in_sandbox", ready)
    assert await tool.ainvoke(request) == "요약 완료"
