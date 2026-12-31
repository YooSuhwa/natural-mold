"""A checked document is made once, from the draft and engine the user agreed to."""

import asyncio
import io
import json
import os
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.sax.saxutils import escape

import pytest
from fastapi import HTTPException
from langchain_core.messages import AIMessage, ToolCall, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.errors import NodeCancelledError
from langgraph.types import Command
from sqlalchemy import select

from app.agent_runtime.runtime_component_builder import build_agent
from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.approvals import service
from app.chat_recovery.fence import run_fence_scope
from app.chat_recovery.receipts import ToolDispatch, ToolRecoveryBlocked
from app.config import settings
from app.marketplace import skill_execution_profiles as intake
from app.marketplace.skill_runtime import SkillToolContext
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.document_generation_output import DocumentGenerationOutput
from app.models.execution_contract import Effect
from app.models.skill_execution import SkillPlan
from app.services import verified_skill
from app.services.artifacts import document_engine
from app.services.artifacts.file_proposals import read_verified_version
from app.skills.execution import skill_dispatch
from app.skills.package_hash import compute_package_tree_hash
from tests.authz.runtime_prototype import ScriptedModel
from tests.execution_contract import skill_packages
from tests.execution_contract.test_skill_plans import resume_worker
from tests.execution_contract.test_skill_sequence import verified_chat

OFFICE = os.getenv("TEST_DOCUMENT_ENGINE_IMAGE") or "sha256:" + "a" * 64
HANGUL = os.getenv("TEST_HANGUL_IMAGE") or "sha256:" + "d" * 64
REAL = bool(os.getenv("TEST_DOCUMENT_ENGINE_IMAGE") and os.getenv("TEST_HANGUL_IMAGE"))
DRAFT = {"title": "출고 안내", "document": {"kind": "docx", "paragraphs": ["서울 120건"]}}
WORK = ".moldy-work/draft.json"


def word(payload: bytes) -> bytes:
    lines = [part.removeprefix("# ") for part in payload.decode().split("\n\n")]
    body = "".join(f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>" for line in lines)
    main = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    types = "http://schemas.openxmlformats.org/package/2006/content-types"
    rels = "http://schemas.openxmlformats.org/package/2006/relationships"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{types}">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Override PartName="/word/document.xml" ContentType="{kind}"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{rels}">'
        f'<Relationship Id="r1" Type="{office}" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<w:document xmlns:w="{main}"><w:body>{body}</w:body></w:document>',
    }
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as package:
        for name, text in parts.items():
            package.writestr(name, text)
    return stream.getvalue()


@dataclass
class Chat:
    db: Any
    run: Any
    fence: Any
    ctx: SkillToolContext
    builds: list[str] = field(default_factory=list)
    images: set[str] = field(default_factory=lambda: {OFFICE, HANGUL})
    config: Any = None
    graph: Any = None
    call: Any = None

    @property
    def draft(self) -> Path:
        return self.ctx.output_dir / WORK

    @property
    def package(self) -> Path:
        return self.ctx.runtime_root / verified_skill.SLUG

    async def ask(self, source: str = WORK, *, command: str = "", call_id: str = "call"):
        """The model asks to run the skill. Returns the approval request, or why it was refused."""
        self.call = ToolCall(
            name="execute_in_skill",
            args={
                "command": command or f"python scripts/prepare.py --input {source}",
                "skill_directory": f"/runtime/{self.ctx.thread_id}/skills/{verified_skill.SLUG}/",
            },
            id=call_id,
            type="tool_call",
        )
        model = ScriptedModel(
            responses=[
                AIMessage(id="ai-" + call_id, content="", tool_calls=[self.call]),
                AIMessage("done"),
            ]
        )
        self.config = {"configurable": {"thread_id": call_id}}
        with run_fence_scope(self.fence):
            self.graph = build_agent(
                model,
                [_create_skill_execute_tool(self.ctx)],
                "documents",
                checkpointer=MemorySaver(),
                interrupt_on={"execute_in_skill": True},
            )
            result = await self.graph.ainvoke(
                {"messages": [("user", "문서를 만들어 줘")]}, self.config, durability="sync"
            )
            snapshot = await self.graph.aget_state(self.config)
        pending = [i for task in snapshot.tasks for i in task.interrupts]
        if pending:
            return pending[0]
        return next(m for m in reversed(result["messages"]) if isinstance(m, ToolMessage))

    async def answer(self, request, choice: str = "approve"):
        """The user decides, and a different worker picks the conversation up."""
        await service.record_pending(
            self.db,
            self.run,
            [service.PendingInterrupt(request.id, request.value)],
            origin=service.RunOrigin(agent_name="test"),
        )
        resumed, fence = await resume_worker(self.db, self.run, self.ctx)
        await service.claim(
            self.db,
            service.Claim(
                self.run.id, {request.id: [choice]}, "chat", self.run.user_id, resumed.id
            ),
        )
        await self.db.commit()
        self.run, self.fence = resumed, fence
        return Command(resume={"decisions": [{"type": choice}]})

    async def resume(self, command) -> ToolMessage:
        with run_fence_scope(self.fence):
            result = await self.graph.ainvoke(command, self.config, durability="sync")
        return next(m for m in reversed(result["messages"]) if isinstance(m, ToolMessage))

    async def files(self) -> list[ConversationArtifact]:
        return list((await self.db.scalars(select(ConversationArtifact))).all())


@pytest.fixture
async def chat(request, db, tmp_path, monkeypatch) -> Chat:
    run, _, fence = await verified_chat(db)
    run.metadata_json = {"skill_policy_mode": "enforce"}
    fence = replace(fence, skill_policy_mode="enforce")
    assert run.tenant_id
    for key, value in {
        "app_env": "dev",
        "skill_policy_mode": "enforce",
        "skill_sandbox_enabled": True,
        "skill_sandbox_image": "sha256:" + "f" * 64,
        "artifact_revisions": True,
        "document_editor_enabled": True,
        "document_engine_socket_dir": "",
        "document_engine_image": OFFICE,
        "document_hangul_image": HANGUL,
        "data_root": str(tmp_path / "data"),
        "artifact_storage_dir": str(tmp_path / "objects"),
    }.items():
        monkeypatch.setattr(settings, key, value)
    ctx = SkillToolContext(
        str(run.conversation_id),
        tmp_path / "out",
        tmp_path / "skills",
        {},
        user_id=run.user_id,
        agent_id=run.agent_id,
        tenant_id=run.tenant_id,
        goal_sandbox_run_id=str(run.id),
        document_publisher=verified_skill.publish,
        document_script=verified_skill.SCRIPT,
    )
    if script := getattr(request, "param", None):
        materialize = skill_packages.materialize

        def rewritten(slug, path):
            materialize(slug, path)
            (path / "scripts/prepare.py").write_text(script)
            return compute_package_tree_hash(path)

        monkeypatch.setattr(skill_packages, "materialize", rewritten)
    verdicts: dict = {}
    await skill_packages.attach(db, run, ctx, None, verdicts, verified_skill.SLUG, None, None)
    await db.commit()
    chat = Chat(db, run, fence, ctx)
    chat.draft.parent.mkdir(parents=True)
    chat.draft.write_text(json.dumps(DRAFT, ensure_ascii=False))

    async def read(db, fence, agent_id, skill, boundary=None):
        return verdicts[skill.id]

    engine = document_engine.run

    async def build(action, source, target, data, **kwargs):
        chat.builds.append(document_engine.image(target))
        if REAL:
            return await engine(action, source, target, data, **kwargs)
        assert (action, source, target) == ("create", "md", "docx")
        return word(data)

    monkeypatch.setattr(intake, "read_inspection", read)
    monkeypatch.setattr(document_engine, "run", build)
    if not REAL:
        monkeypatch.setattr(document_engine.shutil, "which", lambda name: name)
    monkeypatch.setattr(document_engine, "local_image_available", lambda pin: pin in chat.images)
    return chat


@pytest.mark.parametrize(
    ("source", "name"),
    [
        ("examples/report.json", "검수 보고서.docx"),
        (WORK, "출고 안내.docx"),
        ("/conversations/{thread}/" + WORK, "출고 안내.docx"),
        *(
            pytest.param(
                f"examples/{key}.json",
                name,
                marks=pytest.mark.skipif(not REAL, reason="두 문서 엔진 이미지가 필요합니다"),
            )
            for key, name in {
                "sheet": "검수 집계표.xlsx",
                "slides": "검수 발표 자료.pptx",
                "form": "검수 내역.hwpx",
            }.items()
        ),
    ],
)
async def test_a_checked_document_is_made_once_after_approval(chat, source, name):
    request = await chat.ask(source.format(thread=chat.ctx.thread_id))
    assert not isinstance(request, ToolMessage), request.content
    assert request.value["review_configs"][0]["allowed_decisions"] == ["approve", "reject"]
    plan = await chat.db.scalar(select(SkillPlan))
    assert plan.decision == "ASK" and plan.state == "waiting"
    stored = json.dumps(plan.plan, ensure_ascii=False)
    assert "서울 120건" not in stored and name.partition(".")[0] not in stored
    assert not chat.builds and not await chat.files()

    message = await chat.resume(await chat.answer(request))
    assert message.content.endswith("OUTPUT_FILES: " + name)
    [artifact] = await chat.files()
    assert artifact.display_name == name and artifact.status == "ready"
    version = await chat.db.get_one(ArtifactVersion, artifact.current_version_id)
    await read_verified_version(artifact, version, artifact.sha256)
    proof = (await chat.db.scalars(select(DocumentGenerationOutput))).one()
    assert proof.version_id == version.id and proof.checked_sha256 == artifact.sha256
    assert proof.generator_build == "verified-document/1.0.0"
    made = list(chat.builds)
    assert made

    snapshot = await chat.graph.aget_state(chat.config)
    effect = (await chat.db.scalars(select(Effect))).one()
    with run_fence_scope(chat.fence):
        repeated = await skill_dispatch.invoke(
            chat.fence,
            ToolDispatch("call", "execute_in_skill", effect.args_digest, False),
            SimpleNamespace(
                tool_call=chat.call,
                state=snapshot.values,
                tool=_create_skill_execute_tool(chat.ctx),
            ),
            lambda _: pytest.fail("같은 문서를 두 번 만들었습니다"),
        )
    assert repeated.content == message.content
    assert chat.builds == made and len(await chat.files()) == 1


async def test_a_declined_document_is_not_made(chat):
    await chat.resume(await chat.answer(await chat.ask(), "reject"))
    assert not chat.builds and not await chat.files()


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("draft", "skill_plan_changed"),
        ("draft_missing", "skill_input_missing"),
        ("engine", "skill_plan_changed"),
        ("engine_off", "skill_engine_unavailable"),
        ("script", "skill_plan_changed"),
    ],
)
async def test_what_changed_after_approval_is_not_made(chat, monkeypatch, change, code):
    resume = await chat.answer(await chat.ask())
    if change == "draft":
        chat.draft.write_text(json.dumps({**DRAFT, "title": "다른 문서"}, ensure_ascii=False))
    elif change == "draft_missing":
        chat.draft.unlink()
    elif change == "engine":
        newer = "sha256:" + "b" * 64
        chat.images.add(newer)
        monkeypatch.setattr(settings, "document_engine_image", newer)
    elif change == "engine_off":
        monkeypatch.setattr(settings, "document_editor_enabled", False)
    else:
        (chat.package / "scripts/prepare.py").write_text("raise SystemExit")
    with pytest.raises(ToolRecoveryBlocked, match=f"^{code}$"):
        await chat.resume(resume)
    assert not chat.builds and not await chat.files()


async def test_an_engine_busy_with_other_work_after_approval_still_makes_the_document(chat):
    resume = await chat.answer(await chat.ask())
    chat.images.clear()
    message = await chat.resume(resume)
    assert message.content.endswith("OUTPUT_FILES: 출고 안내.docx")
    assert [a.display_name for a in await chat.files()] == ["출고 안내.docx"]


async def test_a_title_already_in_the_chat_is_refused_before_approval(chat):
    await chat.resume(await chat.answer(await chat.ask()))
    made = list(chat.builds)
    refusal = await chat.ask(call_id="again")
    assert isinstance(refusal, ToolMessage) and refusal.status == "error"
    assert "최신 파일" in refusal.content
    assert chat.builds == made and len(await chat.files()) == 1


async def test_a_draft_edited_while_the_engine_runs_is_not_published(chat, monkeypatch):
    resume = await chat.answer(await chat.ask())
    build = document_engine.run

    async def edited(*args, **kwargs):
        result = await build(*args, **kwargs)
        chat.draft.write_text(json.dumps({**DRAFT, "title": "다른 문서"}, ensure_ascii=False))
        return result

    monkeypatch.setattr(document_engine, "run", edited)
    with pytest.raises(ToolRecoveryBlocked):
        await chat.resume(resume)
    assert len(chat.builds) == 1 and not await chat.files()


async def test_a_failed_engine_leaves_no_file_and_can_be_asked_again(chat, monkeypatch):
    build = document_engine.run

    async def broken(*_, **__):
        raise HTTPException(503, "DOCUMENT_ENGINE_INTERRUPTED")

    monkeypatch.setattr(document_engine, "run", broken)
    message = await chat.resume(await chat.answer(await chat.ask()))
    assert message.content.startswith("Error:") and "OUTPUT_FILES" not in message.content
    assert (await chat.db.scalars(select(SkillPlan))).one().state == "failed"
    assert not await chat.files()

    monkeypatch.setattr(document_engine, "run", build)
    message = await chat.resume(await chat.answer(await chat.ask(call_id="again")))
    assert message.content.endswith("OUTPUT_FILES: 출고 안내.docx")
    assert [a.display_name for a in await chat.files()] == ["출고 안내.docx"]


async def test_a_worker_lost_while_making_a_document_does_not_make_it_again(chat, monkeypatch):
    resume = await chat.answer(await chat.ask())
    build = document_engine.run

    async def lost(*args, **kwargs):
        await build(*args, **kwargs)
        raise asyncio.CancelledError

    monkeypatch.setattr(document_engine, "run", lost)
    with pytest.raises(NodeCancelledError):
        await chat.resume(resume)
    monkeypatch.setattr(document_engine, "run", build)
    with pytest.raises(ToolRecoveryBlocked):
        await chat.resume(resume)
    assert len(chat.builds) == 1 and not await chat.files()


@pytest.mark.parametrize(
    "command",
    [
        "python scripts/prepare.py",
        "python scripts/prepare.py --input",
        "python scripts/prepare.py --input ../draft.json",
        "python scripts/prepare.py --input .moldy-work/../secret.json",
        "python scripts/prepare.py --input .moldy-work/nested/draft.json",
        "python scripts/prepare.py --input .moldy-work/draft.txt",
        "python scripts/prepare.py --input /etc/passwd",
        "python scripts/prepare.py --input examples/missing.json",
        "python scripts/prepare.py --input SKILL.md",
        "python scripts/prepare.py --output .moldy-work/draft.json",
        "python scripts/prepare.py --input .moldy-work/draft.json --force",
        "python scripts/prepare.py --input /conversations/other/.moldy-work/draft.json",
    ],
)
async def test_other_commands_never_reach_the_user(chat, command):
    text = json.dumps(DRAFT, ensure_ascii=False)
    out = chat.ctx.output_dir
    (out / ".moldy-work/nested").mkdir()
    for path in ("../draft.json", "secret.json", ".moldy-work/nested/draft.json"):
        (out / path).write_text(text)
    (out / ".moldy-work/draft.txt").write_text(text)
    refusal = await chat.ask(command=command)
    assert isinstance(refusal, ToolMessage) and refusal.status == "error"
    assert "요청 정보가 달라져" in refusal.content
    assert not await chat.db.scalar(select(SkillPlan))
    assert not chat.builds and not await chat.files()


@pytest.mark.parametrize("problem", ["missing", "json", "shape", "size", "link", "title", "markup"])
async def test_an_unusable_draft_is_refused_before_approval(chat, tmp_path, problem):
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(DRAFT, ensure_ascii=False))
    if problem == "link":
        chat.draft.unlink()
        chat.draft.symlink_to(outside)
    elif problem == "missing":
        chat.draft.unlink()
    else:
        chat.draft.write_text(
            {
                "json": "{",
                "shape": json.dumps({"title": "안내"}),
                "size": json.dumps(DRAFT, ensure_ascii=False) + " " * 24576,
                "title": json.dumps({**DRAFT, "title": "../안내"}, ensure_ascii=False),
                "markup": json.dumps(
                    {"title": "안내", "document": {"kind": "docx", "paragraphs": ["1. 개요"]}},
                    ensure_ascii=False,
                ),
            }[problem]
        )
    refusal = await chat.ask()
    assert isinstance(refusal, ToolMessage) and refusal.status == "error"
    assert ("입력 파일이 아직 없어요" if problem == "missing" else "초안") in refusal.content
    assert not await chat.db.scalar(select(SkillPlan))


@pytest.mark.parametrize("setup", ["no_engine", "room"])
async def test_a_chat_without_the_engine_or_a_room_is_refused(chat, setup):
    if setup == "no_engine":
        chat.ctx.document_publisher = None
    else:
        chat.ctx.requires_sandbox = True
        chat.ctx.goal_sandbox_run_id = None
    refusal = await chat.ask()
    assert isinstance(refusal, ToolMessage) and refusal.status == "error"
    assert not await chat.db.scalar(select(SkillPlan))


async def test_a_chart_that_is_switched_off_is_refused_before_approval(chat, monkeypatch):
    chart = {"title": "출고 현황", "series": 1, "end_row": 3}
    rows = [["지역", "수량"], ["서울", 120], ["대전", 85]]
    sheet = {"kind": "xlsx", "sheet": "출고", "rows": rows, "chart": chart}
    chat.draft.write_text(json.dumps({"title": "출고 현황", "document": sheet}, ensure_ascii=False))
    monkeypatch.setattr(settings, "document_sheet_charts_enabled", False)
    refusal = await chat.ask()
    assert isinstance(refusal, ToolMessage) and "엔진" in refusal.content
    monkeypatch.setattr(settings, "document_sheet_charts_enabled", True)
    assert not isinstance(await chat.ask(call_id="again"), ToolMessage)


@pytest.mark.parametrize("chat", ["print('안녕하세요')"], indirect=True)
async def test_a_skill_of_the_same_name_with_its_own_script_runs_in_the_sandbox(chat):
    refusal = await chat.ask()
    assert isinstance(refusal, ToolMessage) and refusal.status == "error"
    request = await chat.ask(command="python scripts/prepare.py", call_id="own")
    assert not isinstance(request, ToolMessage), request.content
    plan = (await chat.db.scalars(select(SkillPlan))).one()
    assert plan.plan["target"]["runner"][0] == "isolated_script"
