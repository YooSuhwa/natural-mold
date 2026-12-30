from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage

from app.services.document_studio import authored
from app.services.document_studio.sources import SourceError


def test_split_program_keeps_order_and_rejects_duplicated_or_missing_parts(tmp_path):
    (tmp_path / "base.py").write_text("x=1")
    (tmp_path / "body.py").write_text("print(x)")
    job = authored.Project(
        studio=2, kind="hwpx", title="자료", program="base.py", parts=["body.py"]
    )
    assert authored.assemble(tmp_path, job) == b"x=1\nprint(x)"
    with pytest.raises(SourceError, match="중복"):
        authored.assemble(tmp_path, job.model_copy(update={"parts": ["base.py"]}))
    with pytest.raises(SourceError, match="제작 코드"):
        authored.assemble(tmp_path, job.model_copy(update={"parts": ["gone.py"]}))


def test_block_severe_render_defects_before_issuing_review():
    with pytest.raises(SourceError, match="5쪽"):
        authored.check_layout([{"page": 5, "issues": ["image_overlap"]}])
    with pytest.raises(SourceError, match="3쪽"):
        authored.check_layout([{"page": 3, "issues": ["duplicate_unit"]}])
    with pytest.raises(SourceError, match="7쪽.*글이 겹칩니다"):
        authored.check_layout([{"page": 7, "issues": ["cell_text_overlap"]}])
    with pytest.raises(SourceError, match="6쪽.*영역"):
        authored.check_layout([{"page": 6, "issues": ["page_overflow"]}])
    authored.check_layout([{"page": 1, "issues": ["split_table"], "check_sparse": True}])


@pytest.mark.asyncio
async def test_duplicate_reference_reuses_only_identical_offsets(monkeypatch):
    from app.tools import saved_documents as tools

    seen = []

    async def ref(kind, path, offset):
        seen.append((path, offset))
        return {"length": 20000, "text": "ok"}

    monkeypatch.setattr(tools.document_engine, "enabled", lambda _: True)
    monkeypatch.setattr(tools.originals, "reference", ref)
    tool = tools.reference_tools([{"slug": "hwpx-studio"}])[0]
    args = {"skill": "hwpx-studio", "path": "UPSTREAM.md"}
    first = await tool.ainvoke(args)
    assert first["text"] == "ok"
    assert first["next_offset"] == 2
    assert "Book.table(cols, header, rows)" in first["runtime"]
    assert "compose_studio_draft" in first["runtime"]
    assert (await tool.ainvoke(args))["duplicate"]
    continued = await tool.ainvoke({**args, "offset": 12000})
    assert continued["text"] == "ok"
    assert "runtime" not in continued
    assert continued["next_offset"] == 12002
    assert seen == [("SKILL.md", 0), ("SKILL.md", 12000)]


@pytest.mark.asyncio
async def test_partial_or_parallel_draft_never_executes_unchecked():
    from app.agent_runtime.studio_turn import respond

    path = f"/conversations/{uuid4()}/.moldy-work/main.py"
    requests = []
    req = SimpleNamespace(messages=[], system_message=None, override=lambda **kw: kw)
    invalid = AIMessage(
        content="",
        invalid_tool_calls=[
            {
                "name": "write_file",
                "id": "x",
                "args": "{",
                "error": "e",
                "type": "invalid_tool_call",
            }
        ],
        response_metadata={"finish_reason": "length"},
    )

    async def bad(request):
        requests.append(request)
        return SimpleNamespace(result=[invalid])

    with pytest.raises(ValueError, match="저장하지"):
        await respond(req, bad)
    assert len(requests) == 2
    calls = [{"name": "edit_file", "id": str(i), "args": {"file_path": path}} for i in range(2)]
    requests.clear()

    async def retry(request):
        requests.append(request)
        return SimpleNamespace(
            result=[AIMessage(content="", tool_calls=calls if len(requests) == 1 else calls[:1])]
        )

    fixed = await respond(req, retry)
    assert len(fixed.result[0].tool_calls) == 1 and len(requests) == 2


def test_only_fill_missing_supported_formula_results():
    from io import BytesIO
    from typing import Any, cast

    from xlsxwriter import Workbook

    from app.services.artifacts import office_checks

    out = BytesIO()
    book = Workbook(out)
    sheet = book.add_worksheet()
    sheet.write_row(0, 0, [3, 4])
    sheet.write_row(1, 0, [4, 5])
    for address, expr in [
        ("D3", "=C4"),
        ("C4", "=SUM(C1:C2)"),
        ("D2", "=C3"),
        ("C1", "=A1*B1"),
        ("D1", "=A1/B1"),
        ("C2", "=A2*B2"),
        ("C3", "=SUM(C1:C2)"),
    ]:
        sheet.write_formula(address, expr, None, cast(Any, ""))
    book.close()
    data, stats = authored.inspect(out.getvalue(), "xlsx")
    assert stats["uncached"] == 0
    _, cells, _ = office_checks.sheet_values(office_checks.read_package(data))
    assert cells["C3"] == "32" and cells["D1"] == "0.75"
    assert cells["D2"] == cells["D3"] == "32"


def test_chart_categories_and_series_reopen_from_source_cells():
    from app.services.artifacts import office_checks
    from app.services.document_studio import calculated

    raw = b"""<chart><ser><cat><numRef><f>Sheet!$B$2:$B$3</f></numRef></cat>
    <val><numRef><f>Sheet!$C$2:$C$3</f></numRef></val></ser></chart>"""
    values = {"B2": "A", "B3": "B", "C2": "10", "C3": "20"}
    out = calculated.chart_caches(raw, "Sheet", values)
    root = office_checks.ElementTree.fromstring(out)
    points = list(office_checks.chart_points(root, "Sheet", values))
    assert [p.text for p, v in points] == ["10", "20"]
    assert calculated.chart_caches(out, "Sheet", values) == out


@pytest.mark.asyncio
async def test_reference_tool_redirects_non_studio_skills_without_opening_files(monkeypatch):
    from app.tools import saved_documents as tools

    async def unexpected(*args):
        pytest.fail("Unapproved reference lookup")

    monkeypatch.setattr(tools.document_engine, "enabled", lambda _: True)
    monkeypatch.setattr(tools.originals, "reference", unexpected)
    tool = tools.reference_tools([{"slug": "hwpx-studio"}, {"slug": "diagram-design"}])[0]
    result = await tool.ainvoke({"skill": "diagram-design", "path": "references/export.md"})
    assert "read_file" in result["error"]
    assert "hwpx-studio" in result["error"] and "pptx-studio" not in result["error"]


@pytest.mark.asyncio
async def test_conflicting_edits_after_retry_defer_only_later_calls_even_on_resume():
    from typing import Any

    from langchain_core.messages import ToolMessage

    from app.agent_runtime.saved_documents import SavedDocumentMiddleware
    from app.agent_runtime.studio_turn import respond

    path = f"/conversations/{uuid4()}/.moldy-work/"
    msg = AIMessage(
        content="",
        tool_calls=[
            {"name": "edit_file", "id": str(i), "args": {"file_path": path + name}}
            for i, name in enumerate(("a.py", "b.py", "./a.py"))
        ],
    )
    calls = []

    async def repeated(request):
        return SimpleNamespace(result=[msg])

    async def dispatch(request):
        calls.append(request.tool_call["id"])
        return ToolMessage(content="checked", tool_call_id=request.tool_call["id"])

    model = SimpleNamespace(system_message=None, override=lambda **kw: kw)
    result = await respond(model, repeated)
    assert [c["id"] for c in result.result[0].tool_calls] == ["0", "1"]
    for index in (2, 0, 1, 2):
        layer = SavedDocumentMiddleware([SimpleNamespace(name="read_studio_reference")])
        req: Any = SimpleNamespace(tool_call=msg.tool_calls[index], state={"messages": [msg]})
        reply = await layer.awrap_tool_call(req, dispatch)
        if index == 2:
            assert isinstance(reply, ToolMessage) and isinstance(reply.content, str)
            assert reply.status == "error" and reply.tool_call_id == "2"
            assert "실행하지 않았습니다" in reply.content
    assert calls == ["0", "1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [True, False])
async def test_mixed_approved_draft_edits_only_continue_after_prior_success(failed):
    import asyncio
    from typing import Any

    from langchain_core.messages import ToolMessage

    from app.agent_runtime.saved_documents import SavedDocumentMiddleware
    from app.agent_runtime.studio_turn import respond

    path = f"/conversations/{uuid4()}/.moldy-work/"
    msg = AIMessage(
        content="",
        id="turn1",
        tool_calls=[
            {"name": "edit_file", "id": "0", "args": {"file_path": path + "a.py"}},
            {"name": "edit_file", "id": "1", "args": {"file_path": path + "a.py"}},
            {"name": "read_file", "id": "2", "args": {"file_path": path + "b.py"}},
        ],
    )
    log = []

    async def repeated(request):
        return SimpleNamespace(result=[msg])

    async def dispatch(request):
        key = request.tool_call["id"]
        log.append("start" + key)
        await asyncio.sleep(0)
        log.append("end" + key)
        return ToolMessage(
            content="Error: rejected"
            if failed and key == "0"
            else "Successfully replaced 1 instance(s)",
            tool_call_id=key,
        )

    model = SimpleNamespace(system_message=None, override=lambda **kw: kw)
    result = await respond(model, repeated)
    assert [c["id"] for c in result.result[0].tool_calls] == ["0", "2"]
    layer = SavedDocumentMiddleware([SimpleNamespace(name="read_studio_reference")])

    async def run(call):
        req: Any = SimpleNamespace(tool_call=call, state={"messages": [msg]})
        return await layer.awrap_tool_call(req, dispatch)

    replies = await asyncio.gather(*(run(c) for c in msg.tool_calls))
    assert "end2" in log
    if failed:
        assert "start1" not in log
        assert isinstance(replies[1], ToolMessage) and replies[1].status == "error"
    else:
        assert log.index("start1") > log.index("end0")


@pytest.mark.asyncio
async def test_repeated_draft_edits_reach_sdk_once_per_path():
    from typing import Any

    from deepagents.middleware.filesystem import _parallel_file_mutation_error
    from langchain.agents.middleware.types import ModelResponse
    from langchain_core.messages import ToolMessage

    from app.agent_runtime.saved_documents import SavedDocumentMiddleware

    path = f"/conversations/{uuid4()}/.moldy-work/"
    calls = [
        {"name": "edit_file", "id": str(i), "args": {"file_path": path + name}}
        for i, name in enumerate(("ppt_build.py", "ppt_build.py", "ppt_s02.py"))
    ]
    msg = AIMessage(
        content="",
        tool_calls=calls,
        additional_kwargs={"tool_calls": [{"id": c["id"]} for c in calls]},
    )

    async def repeated(request):
        return ModelResponse(result=[msg])

    model: Any = SimpleNamespace(messages=[], system_message=None, override=lambda **kw: kw)
    tools = [SimpleNamespace(name="read_studio_reference")]
    result = await SavedDocumentMiddleware(tools).awrap_model_call(model, repeated)
    saved = result.result[0]
    assert isinstance(saved, AIMessage)
    for call in saved.tool_calls:
        req: Any = SimpleNamespace(tool_call=call, state={"messages": [saved]})
        assert _parallel_file_mutation_error(req) is None
    assert [c["id"] for c in saved.tool_calls] == ["0", "2"]
    assert [c["id"] for c in saved.additional_kwargs["tool_calls"]] == ["0", "2"]
    assert len(msg.tool_calls) == 3

    async def edit(request):
        return ToolMessage(
            content="Successfully replaced 1 instance(s)", tool_call_id=request.tool_call["id"]
        )

    req = SimpleNamespace(tool_call=saved.tool_calls[0], state={"messages": [saved]})
    response = await SavedDocumentMiddleware(tools).awrap_tool_call(req, edit)
    assert isinstance(response, ToolMessage) and "다시 요청" in str(response.content)


def test_presentation_guide_includes_a_small_runnable_native_chart_schema():
    import json
    import re

    from app.services.document_studio.originals import runtime_guide

    guide = runtime_guide("pptx")
    marker = re.search(r'<metadata data-pptx-native="chart">([^<]+)</metadata>', guide)
    assert marker
    spec = json.loads(marker[1])
    assert spec["type"] == "column"
    assert spec["show_value_axis_labels"] is True
    assert len(spec["series"][0]["values"]) == len(spec["categories"]) == 2
    assert all(spec[k] > 0 for k in ("width", "height"))
    assert "--native-objects" in guide and "base" in guide


def test_first_page_clip_explains_which_cover_to_fix_without_echoing_private_text():
    with pytest.raises(SourceError) as exc:
        authored.check_layout(
            [{"page": 1, "issues": ["body_clip"], "start": "개인 이름", "end": "부서 이름"}]
        )
    for part in ("표지", "cover", "page(1)", "figures"):
        assert part in str(exc.value)
    assert "이름" not in str(exc.value)
    with pytest.raises(SourceError) as body:
        authored.check_layout([{"page": 3, "issues": ["body_clip"]}])
    assert "3쪽" in str(body.value) and "figures" not in str(body.value)
