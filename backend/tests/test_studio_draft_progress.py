import json
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.services.document_studio import chat_draft as drafts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "fragment", "last"),
    [
        (
            "hwpx",
            "from gosu import Book\nb = Book(preset='refined')\nb.cover('개요', scene=photo)",
            "b.page(1)\nb.para('본문')\nb.save(os.environ['OUTPUT'])",
        ),
        (
            "xlsx",
            "from openpyxl import Workbook\nb = Workbook()\nb.active['A1']='예약'",
            "b.save(os.environ['OUTPUT'])",
        ),
        ("pptx", "from pptx import Presentation\nb = Presentation()", "b.save(sys.argv[1])"),
    ],
)
async def test_unfinished_source_can_resume_without_early_review_or_lost_draft(
    kind, fragment, last
):
    room = str(uuid4())
    tool = drafts.composer({kind})
    args = {"kind": kind, "title": "운영안", "code": fragment}
    with drafts.chat(room, []):
        first = await tool.ainvoke(args)
    assert "error" not in first and "command" not in first
    assert "base" in first["next"] and "OUTPUT" in first["next"]
    messages = [
        AIMessage(content="", tool_calls=[{"name": tool.name, "args": args, "id": "step1"}]),
        ToolMessage(content=json.dumps(first), name=tool.name, tool_call_id="step1"),
    ]
    append = {"base": first["draft"], "code": last}
    with drafts.chat(room, messages):
        done = await tool.ainvoke(append)
    assert done["command"].endswith(done["draft"])
    messages.extend(
        [
            AIMessage(content="", tool_calls=[{"name": tool.name, "args": append, "id": "step2"}]),
            ToolMessage(content=json.dumps(done), name=tool.name, tool_call_id="step2"),
        ]
    )
    with drafts.chat(room, messages):
        obj = drafts.prepare(f"{kind}-studio", done["command"].split()[-1])
        assert obj.code.decode() == fragment + "\n" + last


@pytest.mark.asyncio
async def test_single_cover_can_be_prepared_but_long_reports_continue_before_approval():
    code = "b = Book()\nb.cover('개요', scene=photo)\nb.save(os.environ['OUTPUT'])"
    with drafts.chat(str(uuid4()), []):
        result = await drafts.composer({"hwpx"}).ainvoke(
            {"kind": "hwpx", "title": "표지", "code": code, "complete": True}
        )
    assert result["command"].endswith(result["draft"])
    assert "표지" in result["before_review"] and "본문" in result["before_review"]


@pytest.mark.asyncio
async def test_cover_without_body_requires_confirmation_from_author_not_user():
    room = str(uuid4())
    tool = drafts.composer({"hwpx"})
    code = "b = Book()\nb.cover('표지')\nb.summary([])\nb.save(os.environ['OUTPUT'])"
    args = {"kind": "hwpx", "title": "보고서", "code": code}
    with drafts.chat(room, []):
        draft = await tool.ainvoke(args)
    assert "command" not in draft and "본문" in draft["next"] and "complete" in draft["next"]
    history = [
        AIMessage(content="", tool_calls=[{"name": tool.name, "id": "p1", "args": args}]),
        ToolMessage(content=json.dumps(draft), name=tool.name, tool_call_id="p1"),
    ]
    with drafts.chat(room, history):
        built = await tool.ainvoke(
            {"base": draft["draft"], "old": "b.save", "code": "b.page(1)\nb.para('본문')\nb.save"}
        )
        assert built["command"].endswith(built["draft"])
        final = await tool.ainvoke({"base": draft["draft"], "code": "", "complete": True})
    assert final["command"].endswith(final["draft"]) and final["draft"] == draft["draft"]


@pytest.mark.asyncio
async def test_incomplete_flag_survives_replay_and_later_revision():
    room = str(uuid4())
    tool = drafts.composer({"pptx"})
    code = "import subprocess, os\noutput = os.environ['OUTPUT']"
    args = {"kind": "pptx", "title": "자료", "code": code, "complete": False}
    with drafts.chat(room, []):
        draft = await tool.ainvoke(args)
    assert "draft" in draft and "command" not in draft
    history = [
        AIMessage(content="", tool_calls=[{"name": tool.name, "id": "p1", "args": args}]),
        ToolMessage(content=json.dumps(draft), name=tool.name, tool_call_id="p1"),
    ]
    last = {
        "base": draft["draft"],
        "code": "subprocess.run(['render', '-o', output])",
        "complete": True,
    }
    with drafts.chat(room, history):
        final = await tool.ainvoke(last)
    history.extend(
        [
            AIMessage(content="", tool_calls=[{"name": tool.name, "id": "p2", "args": last}]),
            ToolMessage(content=json.dumps(final), name=tool.name, tool_call_id="p2"),
        ]
    )
    with drafts.chat(room, history):
        assert (
            drafts.prepare("pptx-studio", final["command"].split()[-1]).code.decode()
            == code + "\n" + last["code"]
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "snippet",
    [
        "b = Book()\n# b.save(os.environ['OUTPUT'])",
        "from openpyxl import Workbook\nwb = Workbook()\npath = os.environ['OUTPUT']",
        "b = Book()\nprint('b.save')",
        "b=Book()\nb.cover('제목', scene=photo)\nb.summary([1,2])",
        "b=Book()\nb.cover('제목', scene=photo)\ndst=os.environ['OUTPUT']",
        "b=Book()\nb.table(",
        "b=Book()\nprint(os.path.basename(os.environ['OUTPUT']))",
        "out = Path(os.getenv('OUTPUT'))\nout.parent.mkdir(exist_ok=True)",
        "out = os.getenv('OUTPUT')\nprint(os.path.exists(out))",
        "out = Path(os.environ['OUTPUT'])\nprint(out.stat())",
        "out = Path(os.environ['OUTPUT'])\nprint(out.read_bytes())",
        "b = Book()\ndef write_report():\n    b.save(os.environ['OUTPUT'])",
        "print(Path(sys.argv[0]).resolve())",
        "out = Path(os.environ['OUTPUT'])\nimage.save(out.parent / 'photo.jpg')",
        "out = os.path.dirname(os.environ['OUTPUT'])\nimage.save(os.path.join(out, 'a.png'))",
        "report = Path(os.getenv('OUTPUT'))\nimage.save(report.with_suffix('.png'))",
        "wb = new_workbook()\nout = os.environ['OUTPUT']\n"
        "with open(out, 'rb') as f: print(f.read())",
        "book = Path(os.environ['OUTPUT'])\nwith book.open() as f: print(f.read())",
        "wb = new_workbook()\n"
        "with ZipFile('result.xlsx', mode='r') as archive: print(archive.namelist())",
        "b=Book()\ndef write_report():\n    b.save(os.environ['OUTPUT'])\n"
        "def main():\n    write_report()",
    ],
)
async def test_unfinished_or_no_save_script_never_offers_review_even_if_marked_complete(snippet):
    kind = "xlsx" if "openpyxl" in snippet or "new_workbook" in snippet else "hwpx"
    with drafts.chat(str(uuid4()), []):
        result = await drafts.composer({kind}).ainvoke(
            {"kind": kind, "title": "자료", "code": snippet, "complete": True}
        )
    assert "draft" in result and "command" not in result and "base" in result["next"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "b=Book()\nb.cover('표지')\nb.page(1)\nb.save(os.getenv('OUTPUT'))",
        "wb=new_workbook()\nwb.save(sys.argv[1])",
        "p=Presentation()\nmy_export(p,os.environ['OUTPUT'])",
        "b=Book()\npath = os.environ['OUTPUT']\nb.cover('표지')\n"
        "for i in range(2):\n    b.page(i+1)\nb.save(path)",
        "out = Path(os.environ['OUTPUT'])\nout.parent.mkdir(exist_ok=True)\n"
        "wb = new_workbook()\nwb.save(str(out.resolve()))",
        "b = Book()\ndef write_report():\n    b.save(os.environ['OUTPUT'])\n"
        "if __name__ == '__main__':\n    write_report()",
        "b = Book()\ndef write_report():\n    b.save(os.environ['OUTPUT'])\n"
        "callback = write_report\ncallback()",
        "b = Book()\nPath(os.environ['OUTPUT']).write_bytes(b.as_bytes())",
        "b = Book()\nwith open(os.environ['OUTPUT'], 'wb') as target:\n    b.save(target)",
        "b = Book()\nwith Path(os.environ['OUTPUT']).open('wb') as f:\n    b.save(f)",
        "wb = new_workbook()\nwith ZipFile('result.xlsx', mode='w') as archive: write(wb, archive)",
        "b=Book()\ndef write_report():\n    b.save(os.environ['OUTPUT'])\n"
        "def main():\n    write_report()\nmain()",
    ],
)
async def test_alternative_save_calls_and_dynamic_pages_remain_reviewable(code):
    kind = "hwpx" if "Book" in code else "xlsx" if "workbook" in code else "pptx"
    with drafts.chat(str(uuid4()), []):
        result = await drafts.composer({kind}).ainvoke(
            {"kind": kind, "title": "요청", "code": code}
        )
    assert result["command"].endswith(result["draft"])


@pytest.mark.asyncio
async def test_svg_and_image_files_are_not_a_completed_slide_deck():
    common = (
        "from pathlib import Path\nimport subprocess, os\n"
        "image.save('train.jpg')\n"
        "Path('svg_output/view.svg').write_text('<svg/>')\n"
        "def save(n, s): print(n)\nsave(1, 'svg')"
    )
    tool = drafts.composer({"pptx"})
    with drafts.chat(str(uuid4()), []):
        first = await tool.ainvoke({"kind": "pptx", "title": "평가", "code": common})
        assert "draft" in first and "command" not in first
        assert "command" not in await tool.ainvoke(
            {
                "kind": "pptx",
                "title": "자료",
                "code": common,
                "complete": True,
            }
        )
        done = await tool.ainvoke(
            {
                "kind": "pptx",
                "title": "평가",
                "code": common
                + "\nsubprocess.run(['python','svg_to_pptx.py','-o',os.environ['OUTPUT']])",
            }
        )
        assert "command" in done


@pytest.mark.asyncio
async def test_guard_recovers_a_synthesized_review_before_approval_and_preserves_history():
    from types import SimpleNamespace

    from app.agent_runtime.studio_turn import respond

    key = "g" * 32
    cmd = f"python scripts/prepare.py --input draft-{key}"

    def response(command):
        return SimpleNamespace(
            result=[
                AIMessage(
                    "",
                    tool_calls=[
                        {
                            "name": "execute_in_skill",
                            "id": "x",
                            "args": {"command": command, "skill_directory": "hwpx-studio"},
                        }
                    ],
                )
            ]
        )

    def event(data):
        return ToolMessage(json.dumps(data), name="compose_studio_draft", tool_call_id="c")

    messages = [event({"draft": key, "published": False, "next": "본문을 작성하세요."})]
    request = SimpleNamespace(
        messages=messages,
        system_message=None,
        override=lambda **kw: SimpleNamespace(messages=messages, **kw),
    )
    observed = []

    async def send(req):
        observed.append(req)
        if req.system_message:
            return SimpleNamespace(
                result=[
                    AIMessage(
                        "",
                        tool_calls=[
                            {
                                "name": "compose_studio_draft",
                                "args": {"base": key, "code": "book.page(1)"},
                                "id": "edit",
                            }
                        ],
                    )
                ]
            )
        return response(cmd)

    corrected = await respond(request, send)
    assert corrected.result[0].tool_calls[0]["name"] == "compose_studio_draft"
    assert len(observed) == 2 and request.system_message is None
    messages.append(event({"draft": key, "published": False, "command": cmd}))
    ready = await respond(request, send)
    assert ready.result[0].tool_calls[0]["name"] == "execute_in_skill"
    assert len(observed) == 3


@pytest.mark.asyncio
async def test_legacy_diagnostic_without_traceback_explains_missing_file(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager

    from app.services.document_studio import authored
    from app.services.document_studio.sources import SourceError
    from tests.authz.unit_scope_fixture import unit_context

    @asynccontextmanager
    async def session(*a, **kw):
        yield None

    async def no_inputs(*a, **kw):
        return {}, {}

    async def no_output(*a, **kw):
        return b"DIAGNOSTIC\n"

    monkeypatch.setattr(authored, "tenant_session", session)
    monkeypatch.setattr(authored.sources, "read_inputs", no_inputs)
    monkeypatch.setattr(authored.document_engine, "enabled", lambda x: True)
    monkeypatch.setattr(authored.document_engine, "image", lambda x: "sha256:" + "a" * 64)
    monkeypatch.setattr(authored.document_engine, "run", no_output)
    doc = authored.Project(studio=2, kind="hwpx", title="양식", program="chat.py")
    with pytest.raises(SourceError, match="결과 파일.*OUTPUT"):
        await authored.create(
            unit_context(uuid4()),
            uuid4(),
            "hwpx-studio",
            tmp_path,
            "run",
            doc,
            inline_code=b"b=Book()",
        )
    assert not list(tmp_path.rglob("*.hwpx")) and not list(tmp_path.rglob("*.preview"))


@pytest.mark.asyncio
async def test_added_pages_require_moving_save_to_the_end_of_the_book():
    initial = "b = Book()\nb.cover('안건')\nb.save(os.environ['OUTPUT'])\n"
    tool = drafts.composer({"hwpx"})
    with drafts.chat(str(uuid4()), []):
        call = {"kind": "hwpx", "title": "안건", "complete": True}
        for statement in ["b.page(1)\nb.para('추가 내용')", "b.chapter(1, '검토안')"]:
            result = await tool.ainvoke({**call, "code": initial + statement})
            assert not result.get("command") and "save" in result["next"]
            final = await tool.ainvoke(
                {
                    **call,
                    "code": initial + statement + "\nb.save(os.environ['OUTPUT'])",
                }
            )
            assert final["command"].endswith(final["draft"])


@pytest.mark.asyncio
async def test_incomplete_review_token_cannot_execute_but_issued_tokens_still_resume():
    room = str(uuid4())
    tool = drafts.composer({"hwpx"})
    args = {"kind": "hwpx", "title": "초안", "code": "from gosu import Book\nb=Book()"}
    with drafts.chat(room, []):
        state = await tool.ainvoke(args)
    identifier = "draft-" + state["draft"]
    call = AIMessage(content="", tool_calls=[{"name": tool.name, "args": args, "id": "first"}])
    message = ToolMessage(json.dumps(state), name=tool.name, tool_call_id="first")
    with (
        drafts.chat(room, [call, message]),
        pytest.raises(ValueError, match="Invalid studio draft"),
    ):
        drafts.prepare("hwpx-studio", identifier)
    legacy = {
        "draft": state["draft"],
        "published": False,
        "command": f"python scripts/prepare.py --input {identifier}",
    }
    issued = ToolMessage(json.dumps(legacy), name=tool.name, tool_call_id="first")
    with drafts.chat(room, [call, issued]):
        assert drafts.prepare("hwpx-studio", identifier).code == args["code"].encode()
