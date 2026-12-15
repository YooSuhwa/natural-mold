import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent_runtime.saved_documents import SavedDocumentMiddleware

GUIDE = "read_studio_reference"
LOOKUP = "inspect_saved_document"
SNAPSHOT = json.dumps(
    {"filename": "운행.xlsx", "version_id": "v1", "fields": [{"value": "1" * 2000}]}
)
PUBLISHED = (
    '{"file":"운행.xlsx","structure_checked":true,"published":true}\n\nOUTPUT_FILES: 운행.xlsx'
)


def pair(name, token, args, text, status="success"):
    return [
        AIMessage("", tool_calls=[{"id": token, "name": name, "args": args}]),
        ToolMessage(text, name=name, tool_call_id=token, status=status),
    ]


def workbook(text=PUBLISHED, status="success", command=None):
    command = command or "python scripts/prepare.py --input draft-" + "g" * 32 + "-" + "h" * 64
    return [
        HumanMessage("엑셀을 만들어 줘."),
        *pair(GUIDE, "A", {"skill": "xlsx-studio"}, "guide " * 1000),
        *pair(GUIDE, "B", {"skill": "hwpx-studio"}, "unrelated " * 1000),
        *pair("web_scraper", "url", {}, "evidence " * 1400),
        *pair("compose_studio_draft", "C", {"code": "long_draft " * 500}, "draft"),
        *pair(
            "execute_in_skill",
            "D",
            {"skill_directory": "xlsx-studio", "command": command},
            text,
            status,
        ),
        *pair(LOOKUP, "E", {}, SNAPSHOT),
        AIMessage("엑셀을 만들었습니다."),
    ]


async def call(m):
    mid = SavedDocumentMiddleware([SimpleNamespace(name=GUIDE)])
    state = {"messages": m}
    req: Any = SimpleNamespace(messages=m, state=state)
    req.override = lambda **kwargs: SimpleNamespace(**{**vars(req), **kwargs})
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await mid.awrap_model_call(req, handler)
    assert handler.await_args is not None
    forwarded = handler.await_args.args[0]
    assert forwarded.state is state
    return forwarded.messages


@pytest.mark.asyncio
async def test_only_finished_guides_and_identical_saved_snapshot_leave_the_next_model_context():
    initial = workbook()
    assert await call(initial) == initial
    past = [*initial, HumanMessage("영월 인원을 변경해 줘."), *pair(LOOKUP, "F", {}, SNAPSHOT)]
    before = [m.model_dump() for m in past]
    compact = await call(past)
    assert len(compact) == len(past)
    assert [m.tool_call_id for m in compact if isinstance(m, ToolMessage)] == [
        "A",
        "B",
        "url",
        "C",
        "D",
        "E",
        "F",
    ]
    assert len(compact[2].content) < 150
    assert len(compact[12].content) < 150
    assert [i for i, (m, n) in enumerate(zip(past, compact, strict=True)) if m != n] == [2, 12]
    assert compact[-1].content == SNAPSHOT
    assert [m.model_dump() for m in past] == before
    assert await call(past) == compact


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options",
    [
        {"status": "error"},
        {"text": "rejected"},
        {"text": '{"review":"a","published":false}'},
        {"command": "python scripts/other.py"},
    ],
)
async def test_review_or_failure_cannot_retire_a_guide(options):
    history = [*workbook(**options), HumanMessage("계속 만들어 줘.")]
    assert await call(history) == history


@pytest.mark.asyncio
async def test_new_revision_and_failed_reads_and_current_guide_stay_in_context():
    history = [
        *workbook(),
        HumanMessage("다시 확인해 줘."),
        *pair(LOOKUP, "F", {}, SNAPSHOT, "error"),
        *pair(LOOKUP, "G", {}, SNAPSHOT.replace("v1", "v2")),
        *pair(GUIDE, "H", {"skill": "xlsx-studio", "offset": 12000}, "current " * 1000),
    ]
    compact = await call(history)
    assert compact[3:] == history[3:]


@pytest.mark.asyncio
async def test_no_approval_resume_boundary_from_a_tool_or_context_message():
    messages = [
        *workbook(),
        HumanMessage("context", name="attachment"),
        HumanMessage("summary", additional_kwargs={"lc_source": "summarization"}),
    ]
    assert await call(messages) == messages
