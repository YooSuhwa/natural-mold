from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.agent_runtime import skill_execution_policy
from app.agent_runtime.skill_builder.eval_schema import parse_evals_json
from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.config import settings
from app.marketplace.skill_runtime import (
    SkillRuntimeDescriptor,
    SkillToolContext,
    _per_thread_runtime_root,
)
from app.models.audit_event import AuditEvent
from app.schemas.skill_builder import JsonValue
from app.schemas.skill_evaluation import SkillEvaluationSetCreate
from tests.conftest import TestSession

MAX_EXPECTED_EVAL_CASES = 50


@pytest.mark.asyncio
async def test_execute_in_skill_rejects_python_inline_code_before_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(tmp_path, slug="inline-python")
    tool = _create_skill_execute_tool(ctx)
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)

    result = await tool.ainvoke(
        {
            "skill_directory": "/runtime/thread-sandbox/skills/inline-python/",
            "command": "python -c 'print(123)'",
        }
    )
    event = await _sandbox_event("inline_python")

    assert result == "Error: python command must be `python scripts/<file>.py ...`."
    assert event.event_metadata is not None
    assert event.event_metadata["command_executable"] == "python"
    assert not ctx.output_dir.exists()


@pytest.mark.asyncio
async def test_execute_in_skill_rejects_private_curl_url_even_with_network_enabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(
        tmp_path,
        slug="curl-private",
        execution_profile={"requires_network": True},
    )
    tool = _create_skill_execute_tool(ctx)
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)

    result = await tool.ainvoke(
        {
            "skill_directory": "/runtime/thread-sandbox/skills/curl-private/",
            "command": "curl http://169.254.169.254/latest/meta-data/iam/security-credentials",
        }
    )
    event = await _sandbox_event("curl_url_policy")

    assert result == "Error: curl URL host is not allowed."
    assert event.event_metadata is not None
    assert event.event_metadata["command_executable"] == "curl"
    assert "169.254.169.254" not in str(event.event_metadata)
    assert not ctx.output_dir.exists()


@pytest.mark.asyncio
async def test_execute_in_skill_rejects_curl_file_url_outside_skill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(
        tmp_path,
        slug="curl-file",
        execution_profile={"requires_network": True},
    )
    tool = _create_skill_execute_tool(ctx)
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)

    result = await tool.ainvoke(
        {
            "skill_directory": "/runtime/thread-sandbox/skills/curl-file/",
            "command": "curl file:///etc/passwd",
        }
    )
    event = await _sandbox_event("curl_url_policy")

    assert result == "Error: curl URL host is not allowed."
    assert event.event_metadata is not None
    assert event.event_metadata["command_executable"] == "curl"
    assert "/etc/passwd" not in str(event.event_metadata)
    assert not ctx.output_dir.exists()


@pytest.mark.asyncio
async def test_execute_in_skill_keeps_curl_from_globbing_a_file_url_out_of_the_skill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check reads ``{..}`` as a folder name; curl's globbing would make it ``..``."""
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    ctx = _ctx(tmp_path, slug="curl-glob", execution_profile={"requires_network": True})
    (tmp_path / "outside.txt").write_text("outside-secret\n")
    tool = _create_skill_execute_tool(ctx)

    async def curl(url: str) -> str:
        command = f"curl -s {url}"
        skill_directory = "/runtime/thread-sandbox/skills/curl-glob/"
        return await tool.ainvoke({"skill_directory": skill_directory, "command": command})

    inside = await curl("file://$HOME/scripts/run.py")
    escaped = await curl("file://$HOME/scripts/{..}/{..}/{..}/outside.txt")

    assert inside == "print('ok')\n"
    assert "outside-secret" not in escaped


@pytest.mark.asyncio
async def test_execute_in_skill_keeps_curl_from_reading_a_curlrc_in_the_scripts_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In host mode HOME is the skill copy, so a ``.curlrc`` there would add options."""
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    ctx = _ctx(tmp_path, slug="curl-rc", execution_profile={"requires_network": True})
    copy = ctx.descriptors["curl-rc"].runtime_storage_path
    diverted = tmp_path / "diverted.txt"
    (copy / ".curlrc").write_text(f'output = "{diverted}"\n')
    tool = _create_skill_execute_tool(ctx)

    result = await tool.ainvoke(
        {
            "skill_directory": "/runtime/thread-sandbox/skills/curl-rc/",
            "command": "curl -s file://$HOME/scripts/run.py",
        }
    )

    assert result == "print('ok')\n"
    assert not diverted.exists()


# What a host-mode script or its client library keeps under ``~``, the run's skill copy.
_SKILL_HOME_FILES = {
    ".netrc": "machine api login owner password derived-netrc-token",
    ".config/demo/session.json": '{"session": "derived-session-token"}',
    ".cache/hf/token": "derived-cache-token",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_runtime_name", [None, "agent-0123abcd"])
async def test_execute_in_skill_keeps_curl_file_urls_out_of_the_scripts_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    agent_runtime_name: str | None,
) -> None:
    """Host-mode scripts run with HOME set to the run's skill copy, root or agent-scoped.

    What they cache there holds tokens derived from the skill's credential, which run-secret
    masking does not know. The file tools leave the copy's top dot entries out; so does curl.
    """
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)
    runtime_root = _per_thread_runtime_root(
        tmp_path, "thread-sandbox", agent_runtime_name=agent_runtime_name
    )
    copy = runtime_root / "curl-home"
    package = {"references/data.json": '{"rows": 3}', "scripts/.helper": "package helper"}
    for name, body in {**_SKILL_HOME_FILES, **package}.items():
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        (copy / name).write_text(body)
    # scripts/link leads one level deeper. curl drops ``..`` before it follows links, so to it
    # scripts/link/../.. is the copy's top; following the link first gives scripts/.
    (copy / "scripts" / "sub" / "deeper").mkdir(parents=True)
    (copy / "scripts" / "link").symlink_to(copy / "scripts" / "sub" / "deeper")
    descriptor = SkillRuntimeDescriptor(
        id=uuid.uuid4(),
        slug="curl-home",
        name="Curl Home",
        description="sandbox probe",
        original_storage_path=copy,
        runtime_storage_path=copy,
        execution_profile={"requires_network": True},
    )
    ctx = SkillToolContext(
        thread_id="thread-sandbox",
        tenant_id=uuid.uuid4(),
        output_dir=tmp_path / "outputs",
        runtime_root=runtime_root,
        descriptors={"curl-home": descriptor},
        run_id="run-sandbox",
    )
    tool = _create_skill_execute_tool(ctx)
    base = "/runtime/thread-sandbox"
    if agent_runtime_name:
        base += f"/agents/{agent_runtime_name}"

    async def curl(url: str) -> str:
        skill_directory = f"{base}/skills/curl-home/"
        return await tool.ainvoke({"skill_directory": skill_directory, "command": f"curl -s {url}"})

    refused = (
        "file://$HOME/.netrc",
        "file://${HOME}/.config/demo/session.json",
        f"file://{copy}/.cache/hf/token",
        "file://$HOME/%2Enetrc",
        "file://$HOME/scripts/link/../../.netrc",
    )
    results = {url: await curl(url) for url in refused}
    globbed = await curl("file://$HOME/{.netrc}")
    read = {name: await curl(f"file://$HOME/{name}") for name in package}
    async with TestSession() as db:
        query = select(AuditEvent).where(AuditEvent.action == "skill_security.sandbox_denied")
        denials = (await db.execute(query)).scalars().all()

    assert results == dict.fromkeys(refused, "Error: curl URL path is not allowed.")
    assert [body for body in _SKILL_HOME_FILES.values() if body in globbed] == []
    assert read == package
    assert [event.reason_code for event in denials] == ["curl_url_policy"] * len(refused)
    assert [event for event in denials if ".netrc" in str(event.event_metadata)] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://localhost./",
    ],
)
async def test_execute_in_skill_rejects_nonstandard_loopback_curl_hosts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
) -> None:
    ctx = _ctx(
        tmp_path,
        slug="curl-numeric-host",
        execution_profile={"requires_network": True},
    )
    tool = _create_skill_execute_tool(ctx)
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)

    result = await tool.ainvoke(
        {
            "skill_directory": "/runtime/thread-sandbox/skills/curl-numeric-host/",
            "command": f"curl {url}",
        }
    )

    assert result == "Error: curl URL host is not allowed."
    assert not ctx.output_dir.exists()


@pytest.mark.asyncio
async def test_execute_in_skill_rejects_curl_redirect_following(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(
        tmp_path,
        slug="curl-redirect",
        execution_profile={"requires_network": True},
    )
    tool = _create_skill_execute_tool(ctx)
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)

    result = await tool.ainvoke(
        {
            "skill_directory": "/runtime/thread-sandbox/skills/curl-redirect/",
            "command": "curl -L https://example.com/",
        }
    )

    assert result == "Error: curl option is not allowed."
    assert not ctx.output_dir.exists()


def test_curl_policy_pins_public_dns_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(*_args: object, **_kwargs: object):
        return [(2, 1, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(skill_execution_policy.socket, "getaddrinfo", fake_getaddrinfo)

    args, error = skill_execution_policy._prepare_skill_subprocess_args(
        "curl https://example.com/path",
        resolved=Path("/tmp/skill"),
        env={},
    )

    assert error is None
    assert args is not None
    assert "--resolve" in args
    assert "example.com:443:93.184.216.34" in args


def test_curl_policy_formats_public_ipv6_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(*_args: object, **_kwargs: object):
        return [(10, 1, 6, "", ("2606:2800:220:1:248:1893:25c8:1946", 443, 0, 0))]

    monkeypatch.setattr(skill_execution_policy.socket, "getaddrinfo", fake_getaddrinfo)

    args, error = skill_execution_policy._prepare_skill_subprocess_args(
        "curl https://example.com/path",
        resolved=Path("/tmp/skill"),
        env={},
    )

    assert error is None
    assert args is not None
    assert "example.com:443:[2606:2800:220:1:248:1893:25c8:1946]" in args


def test_curl_policy_rejects_dns_resolution_to_private_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_getaddrinfo(*_args: object, **_kwargs: object):
        return [(2, 1, 6, "", ("10.1.2.3", 443))]

    monkeypatch.setattr(skill_execution_policy.socket, "getaddrinfo", fake_getaddrinfo)

    args, error = skill_execution_policy._prepare_skill_subprocess_args(
        "curl https://private.example/path",
        resolved=Path("/tmp/skill"),
        env={},
    )

    assert args is None
    assert error == "Error: curl URL host is not allowed."


def test_manual_evaluation_sets_have_case_count_limit() -> None:
    evals: list[JsonValue] = [
        {"input": f"case-{index}"} for index in range(MAX_EXPECTED_EVAL_CASES + 1)
    ]

    with pytest.raises(ValidationError):
        SkillEvaluationSetCreate(name="Too many", evals=evals)


def test_manual_evaluation_sets_reject_empty_case_list() -> None:
    with pytest.raises(ValidationError):
        SkillEvaluationSetCreate(name="Empty", evals=[])


def test_package_evals_file_has_case_count_limit() -> None:
    evals = [{"input": f"case-{index}"} for index in range(MAX_EXPECTED_EVAL_CASES + 1)]

    with pytest.raises(ValueError, match="invalid evals/evals.json schema"):
        parse_evals_json(json.dumps({"evals": evals}))


def _ctx(
    tmp_path: Path,
    *,
    slug: str,
    execution_profile: dict[str, bool] | None = None,
) -> SkillToolContext:
    runtime_root = tmp_path / "runtime"
    skill_dir = runtime_root / slug
    scripts_dir = skill_dir / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "run.py").write_text("print('ok')\n")
    descriptor = SkillRuntimeDescriptor(
        id=uuid.uuid4(),
        slug=slug,
        name=slug.title(),
        description="sandbox probe",
        original_storage_path=skill_dir,
        runtime_storage_path=skill_dir,
        execution_profile=execution_profile,
    )
    return SkillToolContext(
        thread_id="thread-sandbox",
        tenant_id=uuid.uuid4(),
        output_dir=tmp_path / "outputs",
        runtime_root=runtime_root,
        descriptors={slug: descriptor},
        run_id="run-sandbox",
    )


async def _sandbox_event(reason_code: str) -> AuditEvent:
    async with TestSession() as db:
        return (
            await db.execute(
                select(AuditEvent).where(
                    AuditEvent.action == "skill_security.sandbox_denied",
                    AuditEvent.reason_code == reason_code,
                )
            )
        ).scalar_one()
