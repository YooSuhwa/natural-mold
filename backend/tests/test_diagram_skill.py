import base64
import io
import uuid

import pytest
from PIL import Image

from app.agent_runtime.skill_executor import RootGoalSkillTool, _create_skill_execute_tool
from app.config import settings
from app.marketplace import diagram_export
from app.marketplace.skill_runtime import SkillRuntimeDescriptor, SkillToolContext


@pytest.mark.asyncio
async def test_export_uses_attached_original_in_isolation_and_only_lists_new_output(
    tmp_path, monkeypatch
):
    slug = "diagram-design"
    skill = tmp_path / "skills" / slug
    (skill / "scripts").mkdir(parents=True)
    original = b"raise AssertionError('never run on host')"
    (skill / "scripts/export_png.py").write_bytes(original)
    directory = tmp_path / "chat"
    work = directory / ".moldy-work"
    work.mkdir(parents=True)
    (work / "d.html").write_text("<svg/>")
    (directory / "before.png").write_bytes(b"old")
    context = SkillToolContext(
        thread_id=str(uuid.uuid4()),
        tenant_id=uuid.uuid4(),
        output_dir=directory,
        runtime_root=skill.parent,
        descriptors={slug: SkillRuntimeDescriptor(uuid.uuid4(), slug, slug, "", skill, skill)},
        goal_sandbox_run_id=str(uuid.uuid4()),
    )
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    monkeypatch.setattr(diagram_export.document_engine, "enabled", lambda kind: kind == "diagram")
    calls = []

    async def render(action, source, target, html, *, assets):
        calls.append((action, source, target))
        assert html == b"<svg/>"
        assert base64.b64decode(assets["script"]) == original
        assert float(assets["scale"]) == 2
        buf = io.BytesIO()
        Image.new("RGB", (12, 12)).save(buf, format="PNG")
        return buf.getvalue()

    monkeypatch.setattr(diagram_export.document_engine, "run", render)
    tool = _create_skill_execute_tool(context)
    assert isinstance(tool, RootGoalSkillTool)
    request = {
        "skill_directory": slug,
        "command": (
            "python3 scripts/export_png.py $OUTPUTS_DIR/.moldy-work/d.html $OUTPUTS_DIR/out.png 2"
        ),
    }
    assert (await tool.for_subagent().ainvoke(request)).startswith("Error:")
    assert not calls
    result = await tool.ainvoke(request)
    assert "OUTPUT_FILES: out.png" in result
    assert "before.png" not in result
    assert calls == [("export", "html", "diagram")]
    assert (await tool.ainvoke(request)).startswith("Error:")
    assert (directory / "before.png").read_bytes() == b"old"
    assert (skill / "scripts/export_png.py").read_bytes() == original


@pytest.mark.asyncio
async def test_export_rejects_other_chats_links_and_invalid_destinations(tmp_path, monkeypatch):
    monkeypatch.setattr(diagram_export.document_engine, "enabled", lambda _: True)
    root = tmp_path / "chat"
    work = root / ".moldy-work"
    work.mkdir(parents=True)
    other = tmp_path / "other.html"
    other.write_bytes(b"<svg/>")
    (work / "link.html").symlink_to(other)
    (work / "a.html").write_bytes(b"<svg/>")

    async def unexpected(*args, **kwargs):
        pytest.fail("invalid export requests must not reach the renderer")

    monkeypatch.setattr(diagram_export.document_engine, "run", unexpected)
    for src, dest, scale in [
        (other, root / "ok.png", "2"),
        (work / "link.html", root / "ok.png", "2"),
        (work / "a.html", root / "../bad.png", "2"),
        (work / "a.html", root / "bad.html", "2"),
        (work / "a.html", root / "bad.png", "nan"),
    ]:
        result = await diagram_export.export_png(tmp_path, root, [str(src), str(dest), scale])
        assert result.startswith("Error:")


@pytest.mark.asyncio
async def test_diagram_checks_the_copy_before_requesting_export_and_keeps_the_draft_private():
    from app.services.document_studio import chat_draft

    tool = chat_draft.composer({"diagram", "xlsx"})
    with chat_draft.chat(str(uuid.uuid4()), []):
        diagram = await tool.ainvoke(
            {
                "kind": "diagram",
                "title": "공정",
                "code": "<svg><text>입고</text><text>15시 비공개 기준</text></svg>",
            }
        )
        sheet = await tool.ainvoke({"kind": "xlsx", "title": "분석", "code": "import os"})
    assert diagram["published"] is False
    assert "export_png.py" in diagram["command"]
    assert "요청한" in diagram["before_export"]
    assert "근거" in diagram["before_export"]
    assert "old" in diagram["before_export"]
    assert "비공개" not in str(diagram)
    assert "before_export" not in sheet


@pytest.mark.asyncio
async def test_diagram_in_chat_validates_and_exports_only_the_approved_revision(
    tmp_path, monkeypatch
):
    import json

    from langchain_core.messages import AIMessage, ToolMessage

    from app.services.document_studio import chat_draft

    root = tmp_path / "skills"
    skill = root / "diagram-design"
    scripts = skill / "scripts"
    scripts.mkdir(parents=True)
    for filename in ("export_png.py", "self_check.py", "verify-geometry.py"):
        (scripts / filename).write_text(f"raise AssertionError('{filename} ran on host')")
    directory = tmp_path / "chat"
    room = str(uuid.uuid4())
    context = SkillToolContext(
        thread_id=room,
        tenant_id=uuid.uuid4(),
        output_dir=directory,
        runtime_root=root,
        descriptors={
            skill.name: SkillRuntimeDescriptor(uuid.uuid4(), skill.name, "도식", "", skill, skill)
        },
        goal_sandbox_run_id=str(uuid.uuid4()),
    )
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    monkeypatch.setattr(diagram_export.document_engine, "enabled", lambda kind: kind == "diagram")
    calls = []

    async def render(action, source, target, html, *, assets):
        calls.append((action, source, target))
        assert html == b"<html>\nnew</html>"
        for asset, name in (
            ("script", "export_png.py"),
            ("check", "self_check.py"),
            ("geometry", "verify-geometry.py"),
        ):
            assert base64.b64decode(assets[asset]) == (scripts / name).read_bytes()
        buf = io.BytesIO()
        Image.new("RGB", (24, 12)).save(buf, format="PNG")
        return buf.getvalue()

    monkeypatch.setattr(diagram_export.document_engine, "run", render)
    tool = _create_skill_execute_tool(context)
    assert isinstance(tool, RootGoalSkillTool)
    compose = chat_draft.composer({"diagram", "pptx"})
    messages = []

    async def compose_one(**args):
        with chat_draft.chat(room, messages):
            result = await compose.ainvoke(args)
        assert "draft" in result
        ident = str(uuid.uuid4())
        messages.extend(
            [
                AIMessage("", tool_calls=[{"name": compose.name, "id": ident, "args": args}]),
                ToolMessage(json.dumps(result), name=compose.name, tool_call_id=ident),
            ]
        )
        return result

    start = await compose_one(kind="diagram", title="여정 도식", code="<html>")
    draft = await compose_one(base=start["draft"], code="old</html>")
    final = await compose_one(base=draft["draft"], old="old", code="new")
    assert not directory.exists()
    request = {"skill_directory": skill.name, "command": final["command"]}
    assert "export_png.py" in final["command"]
    with chat_draft.chat(room, messages[:-1]):
        assert (await tool.ainvoke(request)).startswith("Error:")
    with chat_draft.chat(str(uuid.uuid4()), messages):
        assert (await tool.ainvoke(request)).startswith("Error:")
    with chat_draft.chat(room, messages):
        with pytest.raises(ValueError, match="Invalid studio draft"):
            chat_draft.prepare("pptx-studio", "draft-" + final["draft"])
        assert (await tool.for_subagent().ainvoke(request)).startswith("Error:")
        assert not calls
        result = await tool.ainvoke(request)
        assert "OUTPUT_FILES: 여정 도식.png" in result
        assert calls == [("check_export", "html", "diagram")]
        assert (await tool.ainvoke(request)).startswith("Error:")
    assert {item.name for item in directory.iterdir()} == {"여정 도식.png"}


def test_combined_diagram_checks_are_intercepted_before_approval():
    from langchain_core.messages import AIMessage

    from app.agent_runtime.studio_turn import draft_failure

    args = {
        "skill_directory": "/runtime/skills/diagram-design",
        "command": (
            "python3 scripts/self_check.py $OUTPUTS_DIR/.moldy-work/d.html && "
            "python3 scripts/verify-geometry.py $OUTPUTS_DIR/.moldy-work/d.html"
        ),
    }
    message = AIMessage("", tool_calls=[{"name": "execute_in_skill", "args": args, "id": "check"}])
    assert "한 번" in (draft_failure(message) or "")
