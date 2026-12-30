"""The product's own sentences reach the model unchanged in a chat that hides or blocks names."""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.utils import format_content_with_line_numbers
from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain.tools import ToolRuntime
from langchain_core.tools import StructuredTool

from app.agent_runtime import schedule_stop
from app.approvals.unattended import UNANSWERED, blocked_text
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy
from app.marketplace.document_skills import DOCUMENT_STUDIOS
from app.services.document_studio import originals
from app.services.room_handoffs import _PURPOSES, handoff_text
from tests.app_sources import app_sources

POLICY = GatePolicy(uuid4(), "enforce", prohibit_original=True, surface="web_chat")
BLOCK = replace(POLICY, action="block")
BOTH = pytest.mark.parametrize("policy", [POLICY, BLOCK], ids=["redact", "block"])
TOOL_FAILURES = (
    "agent_runtime/tool_failures.py",
    "approvals/unattended.py",
    "tool_gateway/executors/",
)
TOOL_RESULTS = (
    *TOOL_FAILURES,
    "agent_runtime/studio_turn.py",
    "services/document_studio/",
    "skills/execution/skill_errors.py",
    "tool_gateway/results.py",
    "tool_gateway/saved_calls.py",
    "tools/saved_documents.py",
)
NEVER_IN_A_RESULT = {
    UNANSWERED,
    "기준 항목이 분석표에 없습니다.",
    "열 이름과 항목 이름은 각각 고유해야 합니다.",
}


def _sentences(source: str) -> Iterator[str]:
    """Korean strings of a module without its docstrings. A value in an f-string becomes ``1``."""
    tree = ast.parse(source)
    skipped = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            skipped |= {id(part) for part in node.values}
    for node in ast.walk(tree):
        if id(node) in skipped:
            continue
        if isinstance(node, ast.JoinedStr):
            parts = [p.value if isinstance(p, ast.Constant) else "1" for p in node.values]
            text = "".join(map(str, parts))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
        else:
            continue
        if any("가" <= letter <= "힣" for letter in text):
            yield text


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


async def _changed(policy: GatePolicy, text: str) -> bool:
    try:
        return await inspect_text(policy, text) != text
    except GateRejected:
        return True


async def _caught(policy: GatePolicy, modules: tuple[str, ...]) -> dict[str, list[str]]:
    caught = {
        path: [
            text
            for text in _sentences(source)
            if text not in NEVER_IN_A_RESULT and await _changed(policy, text)
        ]
        for path, source in app_sources().items()
        if path.startswith(modules)
    }
    return {path: texts for path, texts in caught.items() if texts}


@BOTH
async def test_no_tool_result_reads_like_personal_data(policy: GatePolicy) -> None:
    caught = await _caught(policy, TOOL_RESULTS)
    assert not caught, f"이름이나 학과로 읽히는 말을 다른 말로 바꿔 주세요: {caught}"


async def test_no_tool_failure_stops_a_chat_that_blocks_names() -> None:
    policy = replace(POLICY, entity_actions=(("PERSON", "block"),))
    caught = await _caught(policy, TOOL_FAILURES)
    assert not caught, f"이름으로 읽히는 말을 다른 말로 바꿔 주세요: {caught}"
    assert not await _changed(policy, blocked_text("send_mail"))


@BOTH
@pytest.mark.parametrize(("skill", "kind"), DOCUMENT_STUDIOS.items())
async def test_the_guide_of_an_original_studio_reads_unchanged(
    policy: GatePolicy, skill: str, kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def reference(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"text": "Guide", "length": 5}

    monkeypatch.setattr(originals, "reference", reference)
    await originals.stage(tmp_path / skill, skill, kind)
    guide = _read(tmp_path / skill / "SKILL.md")
    told = json.dumps({"runtime": originals.runtime_guide(kind)}, ensure_ascii=False)
    for text in (guide, format_content_with_line_numbers(guide), told):
        assert not await _changed(policy, text)


@BOTH
@pytest.mark.parametrize("offset", [0, 100, 1500, 1899])
async def test_any_part_of_a_long_file_can_be_read(
    policy: GatePolicy, offset: int, tmp_path: Path
) -> None:
    (tmp_path / "log.md").write_text("Sales rose by 3%.\n" * 2_000, encoding="utf-8")
    files = FilesystemMiddleware(backend=FilesystemBackend(root_dir=tmp_path, virtual_mode=True))
    [read_file] = [tool for tool in files.tools if tool.name == "read_file"]
    assert isinstance(read_file, StructuredTool) and read_file.func
    runtime = ToolRuntime(
        state={"messages": []},
        context=None,
        config={},
        stream_writer=lambda _: None,
        tool_call_id="read",
        store=None,
    )
    result = read_file.func(file_path="/log.md", offset=offset, limit=100, runtime=runtime)
    assert f"{offset + 1}-{offset + 100}" in result.content
    assert not await _changed(policy, result.content)


@BOTH
@pytest.mark.parametrize("purpose", _PURPOSES)
async def test_a_room_can_hand_a_result_on(policy: GatePolicy, purpose: str) -> None:
    text = handoff_text(purpose, ["Sales rose by 3%."])
    assert not await _changed(replace(policy, surface="room_text"), text)


@BOTH
async def test_a_scheduled_chat_that_waits_to_stop_goes_on(policy: GatePolicy) -> None:
    stop = schedule_stop.ScheduleStop(uuid4(), "재고가 10개 아래로 내려가면")
    assert not await _changed(policy, "System\n\n" + schedule_stop.prompt(stop))
