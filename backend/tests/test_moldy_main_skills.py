"""The skills of a main chat are read and run from its first question on."""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.config import settings
from app.skills.execution.skill_adapters import isolated
from app.skills.intake import catalog, scanner
from tests.anthropic_wire import tool_use
from tests.authz.d04_support import authz as authz
from tests.claude_requests import rewritten
from tests.skill_intake.test_workflow import run_job, safe
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_links import URL, decide, install_memo
from tests.test_moldy_sent_requests import SAID, Talk, shared, told
from tests.test_moldy_sent_requests import talk as talk
from tests.test_moldy_sessions import SESSIONS
from tests.test_moldy_sessions import configured as configured
from tests.test_moldy_sessions import request as session
from tests.test_template_skill_auto_install import _seed_marketplace

COMMAND = "node scripts/create_docx.cjs --input examples/e2e-docx.json --output report.docx"
MADE = b"PK the report"
ordinary = pytest.mark.parametrize("talk", ["ordinary", "saved key"], indirect=True)


def skill_file(body: dict[str, Any], slug: str) -> str:
    """Where the instructions of a skill are, as the model is told."""
    said = str(body["system"])
    assert f"({slug}/SKILL.md)" in said
    folder = re.search(r"- 스킬 폴더: (/runtime/[^\\\s]+/skills/)", said)
    assert folder
    return f"{folder[1]}{slug}/SKILL.md"


async def connect_memo(talk: Talk, db: Any, monkeypatch: Any, tmp_path: Any) -> None:
    skill, item = await install_memo(db, talk.client, monkeypatch, tmp_path)
    asked = {
        "conversation_id": str(talk.chat),
        "main": await talk.main(),
        "kind": "skill",
        "request_id": str(uuid4()),
        "revision": item["revision"],
        "target_id": skill,
        "operation": "review",
    }
    done = await talk.client.post(URL, json=await decide(talk.client, asked))
    assert done.json()["state"] == "connected", done.text


async def attach_documents(talk: Talk, db: Any, monkeypatch: Any, tmp_path: Any) -> None:
    """The document skills that come with Moldy. Only the container of a script is a fake."""

    async def container(*_: object, **__: object) -> bytes:
        return len(MADE).to_bytes(4, "big") + MADE

    monkeypatch.setattr(isolated, "container", container)
    monkeypatch.setattr(isolated, "require_engine", AsyncMock())
    await _seed_marketplace(db, tmp_path, monkeypatch)
    monkeypatch.setattr(scanner, "scan", safe)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    monkeypatch.setattr(settings, "skill_sandbox_image", "sha256:" + "e" * 64)
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "d" * 64)
    while await catalog.inspect_next(db):
        pass
    for _ in range(2):
        generation = (await talk.main())["main_generation"]
        prepare = {"expected_generation": generation, "intent": "prepare_documents"}
        opened = await talk.client.post(SESSIONS, json={**session(), **prepare})
        assert opened.status_code == 200, opened.text
        for _job in range(0 if talk.address.get("documents") else 3):
            await run_job()
        talk.address["documents"] = True


def make_document(talk: Talk) -> dict[str, Any]:
    """Runs the script in the folder that the model was told of."""
    folder = skill_file(talk.wire.requests[0], "docx-document").removesuffix("/SKILL.md")
    return tool_use("execute_in_skill", {"skill_directory": folder, "command": COMMAND})


@ordinary
async def test_a_text_skill(talk: Talk, db: Any, monkeypatch: Any, tmp_path: Any) -> None:
    await connect_memo(talk, db, monkeypatch, tmp_path)
    (first,) = await talk.post("안녕하세요")
    read = tool_use("read_file", {"file_path": skill_file(first, "memo")})
    _, after = await talk.post("오늘 회의를 메모해 주세요", [read], SAID)
    await talk.post("고마워요")

    assert "메모를 정리하세요." in told(after)
    assert {shared(body) for body in talk.wire.requests} == {shared(first)}
    assert not rewritten(talk.wire.requests)


@ordinary
async def test_a_document_skill(talk: Talk, db: Any, monkeypatch: Any, tmp_path: Any) -> None:
    await attach_documents(talk, db, monkeypatch, tmp_path)
    (first,) = await talk.post("안녕하세요")
    assert skill_file(first, "docx-document")
    await talk.post("보고서를 문서로 만들어 주세요", [make_document(talk)])
    assert (await talk.last()).status == "interrupted"
    (after,) = await talk.reply({"type": "approve"})
    await talk.post("고마워요")

    assert "OUTPUT_FILES: report.docx" in told(after)
    assert {shared(body) for body in talk.wire.requests} == {shared(first)}
    assert not rewritten(talk.wire.requests)
