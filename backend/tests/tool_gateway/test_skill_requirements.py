from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_tool_loader, skill_sandbox
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.skill_builder.eval_runner import run_eval_skill_command
from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.agent_runtime.skill_tool_dependencies import build_skill_dependency_tool_configs
from app.authz import runtime
from app.config import settings
from app.exceptions import AppError
from app.mcp import sdk
from app.models.installation_plan import SkillToolRequirement
from app.models.mcp_tool import AgentMcpToolLink
from app.models.resource_policy import ResourcePolicy
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.tool import AgentToolLink, Tool
from app.schemas.tool_requirements import Requirement
from app.services.authorized_runtime import prepare_authorized_runtime
from app.services.skill_evaluation_access import (
    AuthorizedEvaluationSkill,
    SkillEvaluationAccessPlanner,
)
from app.services.skill_requirements import requirement_version, rows
from app.skills import staging
from app.skills.catalog_bindings import name_bindings
from app.skills.intake import scanner
from app.skills.prompt import build_skills_prompt
from app.tool_gateway.gateway import Gateway
from tests.authz.d04_support import add_server, add_tool
from tests.authz.e01_support import add_skill, seed
from tests.authz.f05_support import CALLER, OWNER, enforce, identity, loaded, shared_agent
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.skill_intake.test_manifest import package
from tests.skill_intake.test_workflow import KEY, ROOT, TEXT, run_job, safe, setup
from tests.test_mcp_call_limit import _linked_config, _run_config
from tests.test_skills_api_regression import _skill_md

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


async def _search_tool(db: AsyncSession, name: str, **owner: UUID) -> Tool:
    tool = await add_tool(db, name=name, **owner)
    tool.definition_key = "research_search"
    await db.commit()
    return tool


def _attached(tool: Tool) -> dict[str, Any]:
    return {"definition_key": tool.definition_key, "name": tool.name, "tool_id": str(tool.id)}


async def _save_link(db: AsyncSession, revision: UUID, tool: Tool) -> None:
    ctx = unit_context(TEST_USER_ID)
    target = Requirement(
        logical_key="research_search",
        kind="tool",
        target_id=tool.id,
        required=True,
        exposure="skill",
        operations=["read"],
    )
    version = await requirement_version(db, ctx, target)
    db.add(
        SkillToolRequirement(
            skill_revision_id=revision,
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            definition_digest=version,
            **target.model_dump(),
        )
    )
    await db.commit()


async def test_the_agents_own_search_tool_answers_when_the_organization_has_several(
    db: AsyncSession,
) -> None:
    await seed(db)
    context = unit_context(TEST_USER_ID)
    deep_research = {
        "execution_profile": {"tool_dependencies": ["research_search"]},
        "revision_id": str(uuid4()),
    }
    mine = await _search_tool(db, "mine")
    colleagues = await _search_tool(db, "colleagues", owner=OWNER)
    second = await _search_tool(db, "second")
    linked = {"research_search": "mine"}
    assert await name_bindings(db, context, deep_research, [_attached(mine)]) == linked
    unversioned = {**deep_research, "revision_id": ""}
    assert await name_bindings(db, context, unversioned, [_attached(mine)]) == linked
    both = [_attached(mine), _attached(second)]
    assert not await name_bindings(db, context, deep_research, both)
    assert not await name_bindings(db, context, deep_research, [_attached(colleagues)])
    mine.enabled = False
    await db.commit()
    assert not await name_bindings(db, context, deep_research, [_attached(mine)])


async def test_a_saved_link_yields_to_the_agents_own_tool_but_keeps_its_definition(
    db: AsyncSession,
) -> None:
    await seed(db)
    context, revision = unit_context(TEST_USER_ID), uuid4()
    deep_research = {
        "execution_profile": {"tool_dependencies": ["research_search"]},
        "revision_id": str(revision),
    }
    saved, mine = await _search_tool(db, "saved"), await _search_tool(db, "mine")
    await _save_link(db, revision, saved)
    both = [_attached(mine), _attached(saved)]
    assert await name_bindings(db, context, deep_research, [_attached(mine)]) == {
        "research_search": "mine"
    }
    assert await name_bindings(db, context, deep_research, both) == {"research_search": "saved"}
    saved.description = "바뀐 설명"
    await db.commit()
    assert not await name_bindings(db, context, deep_research, [_attached(saved)])


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_a_shared_agents_search_tool_answers_its_caller_until_it_is_revoked(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(db)
    agent = await shared_agent(db, mode="fixed")
    tool = await _search_tool(db, "sources", owner=OWNER)
    skill = await add_skill(db, owner=OWNER, slug="deep-research")
    skill.execution_profile = {"tool_dependencies": ["research_search"]}
    skill.current_revision_id = uuid4()
    db.add_all(
        [
            AgentToolLink(agent_id=agent.id, tool_id=tool.id),
            AgentSkillLink(agent_id=agent.id, skill_id=skill.id),
        ]
    )
    await db.commit()
    authz = enforce(
        (f"user:{CALLER}", "can_run", f"agent:{agent.id}"),
        (f"user:{OWNER}", "can_use", f"llm_model:{agent.model_id}"),
    )
    monkeypatch.setattr(runtime, "_current", authz)

    async def bindings() -> list[dict[str, str]]:
        run = await prepare_authorized_runtime(
            await loaded(db, agent),
            path="chat",
            context=unit_context(CALLER),
            db=db,
            identity=identity(agent),
            authz=authz,
        )
        return [raw["tool_bindings"] for raw in run.agent_skills]

    assert await bindings() == [{"research_search": "sources"}]
    await db.execute(update(AgentToolLink).values(link_status="broken"))
    await db.commit()
    db.expire_all()
    await db.refresh(agent)
    assert await bindings() == [{}]


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_the_editor_connects_a_declared_tool_under_the_name_that_runs_look_for(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    created = await client.post(
        "/api/skills", json={"name": "Stock", "description": "d", "content": _skill_md("stock")}
    )
    assert created.status_code == 201, created.text
    skill = await db.get_one(Skill, UUID(created.json()["id"]))
    skill.execution_profile = {
        "tool_dependencies": [
            {"key": "inventory", "definition_key": "http_request", "reason": "재고를 확인합니다"},
            {
                "key": "calendar_read",
                "mcp": {"origin": "https://mcp.example.test", "tool": "calendar-tool"},
                "required": False,
            },
            "research_search",
        ]
    }
    inventory = await add_tool(db, name="inventory")
    await add_tool(db, name="colleagues", owner=OWNER)
    _, calendar = await add_server(db, name="calendar")
    elsewhere, _ = await add_server(db, name="elsewhere")
    elsewhere.url = "https://other.example.test/mcp"
    await db.commit()
    path = f"/api/skills/{skill.id}/tool-requirements"

    async def opened() -> tuple[dict[str, str], dict[str, Any]]:
        response = await client.get(path)
        assert response.status_code == 200, response.text
        return {"If-Match": response.headers["etag"]}, response.json()

    version, view = await opened()
    declared = {entry["key"]: entry for entry in view["declared"]}
    assert {key: entry["reason"] for key, entry in declared.items()} == {
        "inventory": "재고를 확인합니다",
        "calendar_read": None,
        "research_search": None,
    }
    targets = {
        key: [
            (row["logical_key"], row["target_id"], row["required"]) for row in entry["candidates"]
        ]
        for key, entry in declared.items()
    }
    assert targets == {
        "inventory": [("inventory", str(inventory.id), True)],
        "calendar_read": [("calendar_read", str(calendar.id), False)],
        "research_search": [],
    }

    async def names() -> dict[str, str]:
        await db.refresh(skill)
        raw = {
            "execution_profile": skill.execution_profile,
            "revision_id": str(skill.current_revision_id),
        }
        return await name_bindings(db, unit_context(TEST_USER_ID), raw, [_attached(inventory)])

    assert not any(entry["blocked"] for entry in declared.values())
    [row] = declared["inventory"]["candidates"]
    stray = {**row, "logical_key": f"tool.{uuid4().hex}"}
    saved = await client.put(path, headers=version, json={"requirements": [stray]})
    assert saved.status_code == 200, saved.text
    assert not await names()
    version, view = await opened()
    assert [entry["key"] for entry in view["declared"]] == list(declared)
    saved = await client.put(path, headers=version, json={"requirements": [row]})
    assert saved.status_code == 200, saved.text
    assert await names() == {"inventory": "inventory"}


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_the_editor_is_told_which_declared_tools_the_company_turned_off(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    created = await client.post(
        "/api/skills", json={"name": "Stock", "description": "d", "content": _skill_md("stock")}
    )
    skill = await db.get_one(Skill, UUID(created.json()["id"]))
    remote = {"origin": "https://mcp.example.test", "tool": "calendar-tool"}
    skill.execution_profile = {
        "tool_dependencies": [
            {"key": "inventory", "definition_key": "http_request"},
            {"key": "calendar_read", "mcp": remote},
            "research_search",
            "tavily_search",
        ]
    }
    off = await add_tool(db, name="off")
    left = await add_tool(db, name="left")
    search = await _search_tool(db, "search")
    server, remote_tool = await add_server(db, name="calendar")
    tenant = unit_context(TEST_USER_ID).tenant_id

    async def turn_off(*keys: str) -> None:
        for key in keys:
            db.add(ResourcePolicy(tenant_id=tenant, resource_key=key, enabled=False))
        await db.commit()

    await turn_off(f"tool:{off.id}", f"tool:{search.id}", f"mcp_server:{server.id}")
    path = f"/api/skills/{skill.id}/tool-requirements"
    response = await client.get(path)
    view = response.json()
    assert {
        entry["key"]: ([row["target_id"] for row in entry["candidates"]], entry["blocked"])
        for entry in view["declared"]
    } == {
        "inventory": ([str(left.id)], False),
        "calendar_read": ([], True),
        "research_search": ([], True),
        "tavily_search": ([], False),
    }
    gone = {str(off.id), str(search.id), str(remote_tool.id)}
    assert set(view["turned_off"]) == gone

    [row] = view["declared"][0]["candidates"]
    version = {"If-Match": response.headers["etag"]}
    saved = await client.put(path, headers=version, json={"requirements": [row]})
    assert saved.status_code == 200, saved.text
    await turn_off(f"tool:{left.id}")
    view = (await client.get(path)).json()
    assert view["requirements"] == [row]
    assert set(view["turned_off"]) == {*gone, str(left.id)}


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
