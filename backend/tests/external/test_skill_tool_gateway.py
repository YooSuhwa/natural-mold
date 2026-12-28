"""Exercise the mounted skill's local command and guardrails with the isolated CI sandbox."""

import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.config import settings
from app.marketplace.skill_runtime import SkillRuntimeDescriptor, SkillToolContext
from app.tool_gateway.gateway import Gateway
from tests.conftest import TestSession
from tests.test_guardrail_middleware import RRN, SECRET, _model, _run, _stored

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_GOAL_SANDBOX_TEST") != "1", reason="needs an isolated OpenSandbox server"
)


async def test_local_command_keeps_argument_and_result_guards_without_external_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings.skill_sandbox_domain.startswith(("127.0.0.1:", "localhost:"))
    assert settings.skill_sandbox_use_server_proxy and settings.skill_sandbox_enabled
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)
    external: list[str] = []

    async def no_dispatch(*_args: Any, **_kwargs: Any) -> None:
        external.append("external")
        raise AssertionError("Local skill commands must stay in the sandbox")

    monkeypatch.setattr(Gateway, "execute", no_dispatch)
    monkeypatch.setattr("app.agent_runtime.skill_executor._run_on_host", no_dispatch)
    root, outputs = tmp_path / "skills", tmp_path / "outputs"
    skill = root / "demo"
    (skill / "scripts").mkdir(parents=True)
    outputs.mkdir()
    (skill / "SKILL.md").write_text("---\nname: demo\n---\n")
    (skill / "scripts" / "run.py").write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "assert os.getuid() == 1000 and Path.cwd() == Path('/workspace/skill')\n"
        "Path('/workspace/outputs/result.txt').write_text(sys.argv[1])\n"
        f"print('완료 {RRN}')\n"
    )
    descriptor = SkillRuntimeDescriptor(
        uuid4(),
        "demo",
        "Demo",
        "synthetic",
        skill,
        skill,
        execution_profile={"requires_sandbox": True},
    )
    ctx = SkillToolContext(
        thread_id=str(uuid4()),
        tenant_id=uuid4(),
        runtime_root=root,
        output_dir=outputs,
        descriptors={"demo": descriptor},
    )
    tool = _create_skill_execute_tool(ctx)

    async def invoke(argument: str) -> ToolMessage:
        command = f"python scripts/run.py {argument}"
        call = {
            "name": tool.name,
            "args": {"skill_directory": "/skills/demo", "command": command},
            "id": "skill-command",
            "type": "tool_call",
        }
        model = _model(AIMessage(content="", tool_calls=[call]), AIMessage(content="완료"))
        agent, config, _ = await _run(model, "샘플을 실행해 주세요", tools=[tool])
        result = next(m for m in await _stored(agent, config) if isinstance(m, ToolMessage))
        assert RRN not in str(model.seen[-1])
        return result

    denied = await invoke(SECRET)
    assert denied.status == "error" and "실행 전에" in str(denied.content)
    assert not (outputs / "result.txt").exists()
    completed = await invoke("synthetic")
    assert completed.status == "success" and "완료 [주민등록번호]" in str(completed.content)
    assert RRN not in str(completed.content)
    assert (outputs / "result.txt").read_text() == "synthetic"
    assert not external
