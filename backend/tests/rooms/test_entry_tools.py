"""Model tools cannot turn a personal chat capability into authority over a room."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path
from textwrap import dedent
from uuid import uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.assistant.tools import read_tools
from app.agent_runtime.assistant.tools.write_tools.context import WriteToolContext
from app.agent_runtime.assistant.tools.write_tools.cron import build_cron_tools
from app.conversation_reference import queries
from app.conversation_reference.queries import ReferenceScope, ReferenceUnavailable
from app.models.agent_trigger import AgentTrigger
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.sqlite_test_engine import TestSession
from tests.test_chat_resource_context_support import seed_resource_context
from tests.test_conversation_reference import OWNER, _allow, _artifact, _conversation

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from rooms_contract.entry_tools import (  # noqa: E402
    APP,
    CRON,
    REFERENCE,
    Entry,
    check,
    discover,
    scan_module,
)


def test_registered_tool_entries_have_reviewed_room_contracts() -> None:
    assert check(discover()) == []


@pytest.mark.parametrize(
    ("source", "tool", "selector"),
    [
        (
            """
            async def copy(target_conversation_id): ...
            exported = StructuredTool.from_function(coroutine=copy, name="export")
            """,
            "export",
            "target_conversation_id",
        ),
        (
            """
            class Payload(BaseModel):
                target: str = Field(alias="threadId")
            @tool("copy", args_schema=Payload)
            def callback(target): ...
            """,
            "copy",
            "threadId",
        ),
        (
            """
            def read(artifact_id): ...
            def build(): return tool("read", read, Payload, "Read one file")
            """,
            "read",
            "artifact_id",
        ),
        (
            """
            from langchain_core.tools import tool as register
            class Ref(BaseModel):
                conversation_id: str
            class Request(BaseModel):
                refs: list[Ref]
            class Extended(Request): ...
            @register(args_schema=Extended)
            def nested(refs): ...
            """,
            "nested",
            "refs.conversation_id",
        ),
    ],
)
def test_new_id_receiving_tool_needs_a_review(source: str, tool: str, selector: str) -> None:
    entry = Entry("new/tool.py", tool, (selector,))
    actual = scan_module(entry.module, dedent(source))
    assert actual == {entry}
    assert f"unreviewed: {entry}" in check(actual)


def test_implicit_tool_and_changed_selector_fail_the_review() -> None:
    original = Entry(REFERENCE, "read_conversation", ("conversation_id",))
    changed = Entry(REFERENCE, "read_conversation", ("thread_id",))
    extra = Entry(REFERENCE, "all_files")
    source = """
        @tool
        async def all_files(): ...
        @tool
        async def read_conversation(thread_id): ...
    """
    actual = scan_module(REFERENCE, dedent(source))
    assert actual == {changed, extra}
    issues = check(actual)
    assert f"missing or changed: {original}" in issues
    assert f"unreviewed: {extra}" in issues
    assert f"unreviewed: {changed}" in issues
    assert scan_module("ordinary.py", "@tool\ndef untouched(query: str): ...") == set()
    assert scan_module("new/tools.py", "@tool\ndef recall(): return state.get('thread_id')") == {
        Entry("new/tools.py", "recall")
    }


def test_room_execution_selectors_require_review_but_room_directory_ids_do_not(
    tmp_path: Path,
) -> None:
    (tmp_path / "tools.py").write_text(
        dedent("""
        from langchain_core.tools import tool
        from app.models.room_work_execution import RoomExecutionBinding as Binding

        @tool
        def select_by_id(room_assignment_id): ...
        @tool
        def inspect_binding(room_execution_binding_id): ...
        @tool
        def resolve_binding(binding_id): return db.get(Binding, binding_id)
        @tool
        def is_current(assignment_id): return cfg.room_execution.assignment_id == assignment_id
        @tool
        def current(): return config.get("room_execution")
        @tool
        def directory(room_id): return find_room(room_id)
        @tool
        def widget(binding_id): return mcp.binding(binding_id)
        """),
        encoding="utf-8",
    )
    expected = {
        Entry("tools.py", "select_by_id", ("room_assignment_id",)),
        Entry("tools.py", "inspect_binding", ("room_execution_binding_id",)),
        Entry("tools.py", "resolve_binding", ("binding_id",)),
        Entry("tools.py", "is_current", ("assignment_id",)),
        Entry("tools.py", "current"),
    }
    actual = discover(tmp_path)
    assert actual == expected
    changed = check(discover() | actual)
    assert set(changed) == {f"unreviewed: {entry}" for entry in expected}


@pytest.mark.parametrize(
    "tool",
    [
        "update_cron_schedule",
        "delete_cron_schedule",
        "enable_cron_schedule",
        "disable_cron_schedule",
    ],
)
def test_personal_schedule_writes_keep_the_name_selector_in_the_review(tool: str) -> None:
    source = (APP / CRON).read_text(encoding="utf-8")
    tree = ast.parse(source)
    callback = next(
        n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == tool
    )
    next(arg for arg in callback.args.args if arg.arg == "schedule_name").arg = "new_selector"
    original = scan_module(CRON, source)
    mutated = scan_module(CRON, ast.unparse(tree))
    reviewed = next(entry for entry in original if entry.tool == tool)
    assert "schedule_name" in reviewed.selectors
    changed = Entry(CRON, tool, tuple(key for key in reviewed.selectors if key != "schedule_name"))
    assert mutated == (original - {reviewed}) | {changed}
    issues = check(mutated)
    assert f"missing or changed: {reviewed}" in issues
    assert f"unreviewed: {changed}" in issues


async def test_room_source_cannot_be_a_personal_history_origin_or_target(
    db: AsyncSession, tmp_path: Path
) -> None:
    seeded = await seed_resource_context(db)
    await _allow(db)
    agent = seeded.agent
    earlier = await _conversation(db, agent, "private text")
    room = await _conversation(db, agent, "room text")
    await db.commit()
    private_file = await _artifact(earlier.id, agent.id, tmp_path, "private.txt")
    room_file = await _artifact(room.id, agent.id, tmp_path, "room.txt")
    # Set the synthetic source only after creating its existing file. The private
    # artifact writer itself closes once the conversation acquires the room source.
    room.source = "room"
    await db.commit()

    private = ReferenceScope(OWNER, agent.id, seeded.conversation.id)
    assert [hit.id for hit in await queries.search_conversations(db, private, "")] == [earlier.id]
    assert [hit.id for hit in await queries.list_artifacts(db, private)] == [private_file]
    assert await queries.list_artifacts(db, private, conversation_id=room.id) == []
    with pytest.raises(ReferenceUnavailable):
        await queries.read_conversation(db, private, room.id)
    with pytest.raises(ReferenceUnavailable):
        await queries.read_artifact(db, private, room_file)
    # C3 resolves its destination through this same-owner query before posting any message.
    assert await queries.message_target(db, private, earlier.id) == earlier.title
    assert await queries.message_target(db, private, room.id) is None

    bound = ReferenceScope(OWNER, agent.id, room.id)
    with pytest.raises(ReferenceUnavailable):
        await queries.search_conversations(db, bound, "")
    with pytest.raises(ReferenceUnavailable):
        await queries.read_artifact(db, bound, private_file)


async def test_assistant_cannot_read_or_mutate_a_schedule_bound_to_a_room(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = await seed_unit_room_execution(db)
    defaults = {
        "org_id": rows.actor.org_id,
        "tenant_id": rows.actor.tenant_id,
        "user_id": rows.actor.user_id,
        "agent_id": rows.agent.id,
        "trigger_type": "interval",
        "schedule_config": {"interval_minutes": 30},
        "input_message": "Synthetic schedule",
        "status": "paused",
    }
    personal = AgentTrigger(**defaults, name="Personal")
    target = AgentTrigger(
        **defaults, name="Hidden target", target_conversation_id=rows.conversation.id
    )
    result = AgentTrigger(
        **defaults, name="Hidden result", schedule_conversation_id=rows.conversation.id
    )
    db.add_all([personal, target, result])
    await db.commit()
    monkeypatch.setattr(read_tools, "async_session_factory", TestSession)
    reads = {t.name: t for t in read_tools.build_read_tools(db, rows.agent.id, rows.actor)}
    writes = {
        t.name: t
        for t in build_cron_tools(WriteToolContext(TestSession, rows.agent.id, rows.actor))
    }
    listed = json.loads(await reads["list_cron_schedules"].ainvoke({}))
    assert [entry["id"] for entry in listed] == [str(personal.id)]
    assert (
        json.loads(await reads["get_cron_schedule"].ainvoke({"schedule_id": str(personal.id)}))[
            "name"
        ]
        == personal.name
    )
    assert (
        await writes["update_cron_schedule"].ainvoke(
            {"schedule_name": personal.name, "name": "Renamed personal"}
        )
        == "스케줄 수정 완료."
    )
    missing = await reads["get_cron_schedule"].ainvoke({"schedule_id": str(uuid4())})
    assert missing == "스케줄을 찾을 수 없습니다."

    state = select(
        AgentTrigger.id,
        AgentTrigger.name,
        AgentTrigger.status,
        AgentTrigger.target_conversation_id,
        AgentTrigger.schedule_conversation_id,
    ).order_by(AgentTrigger.id)
    before = (await db.execute(state)).all()
    for hidden in (target, result):
        by_id = {"schedule_id": str(hidden.id)}
        assert await reads["get_cron_schedule"].ainvoke(by_id) == missing
        for selector in (by_id, {"schedule_name": hidden.name}):
            for name in ("enable_cron_schedule", "disable_cron_schedule", "delete_cron_schedule"):
                assert await writes[name].ainvoke(selector) == missing
            assert (
                await writes["update_cron_schedule"].ainvoke({**selector, "name": "Changed"})
                == missing
            )
    assert (await db.execute(state)).all() == before


async def test_room_news_sdk_injects_the_call_id_and_uses_the_bound_connection(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from app.agent_runtime.prepared_run_tool_inputs import prepared_tool_set
    from app.agent_runtime.tool_factory import create_tool_for_runtime
    from app.agent_runtime.tools.room_question import room_ask_user
    from app.config import settings
    from app.conversation_gate.room_model_tools import allowed_room_tools
    from tests.rooms.test_room_native_connection_scope import _bind, _configuration, _linked_news

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    resource = await _linked_news(db, rows)
    credential = await _bind(db, rows, resource)
    cfg = await _configuration(db, rows)
    prepared = prepared_tool_set(
        cfg.tools_config,
        create_tool=create_tool_for_runtime,
        allow_mcp=True,
        stored_policy=False,
        ask_user_tool=room_ask_user,
    )
    assert cfg.conversation_gate is not None and cfg.room_execution is not None
    offered = allowed_room_tools(cfg.conversation_gate, cfg.room_execution, prepared.tools)
    schemas = {
        tool.name: set(schema.model_json_schema()["properties"])
        for tool in offered
        if isinstance(schema := tool.tool_call_schema, type) and issubclass(schema, BaseModel)
    }
    assert schemas == {"naver_search_news": {"query"}, "ask_user": {"question", "options"}}

    [news] = [tool for tool in offered if tool.name == "naver_search_news"]
    dispatch = AsyncMock(return_value="3")
    monkeypatch.setattr("app.agent_runtime.room_news_connection._news_count", dispatch)
    await news.ainvoke(
        {"name": news.name, "args": {"query": "weather"}, "id": "news-call-1", "type": "tool_call"}
    )
    dispatch.assert_awaited_once()
    assert dispatch.await_args is not None
    selection, query, call_id = dispatch.await_args.args
    assert (query, call_id) == ("weather", "news-call-1")
    assert (selection.tool_id, selection.credential_id) == (resource.id, credential.id)
    assert (selection.context.binding_id, selection.context.run_id) == (
        rows.binding.id,
        rows.run.id,
    )
    assert selection.context.credential_subject_user_id == rows.actor.user_id


async def test_room_clock_sdk_has_no_selectors_and_preserves_the_ordinary_builtin(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.room_clock_approval import is_room_clock_tool, selected_clock_id
    from app.agent_runtime.tool_factory import create_tool_for_runtime
    from app.config import settings
    from app.conversation_gate.room_model_tools import allowed_room_tools
    from app.models.tool import AgentToolLink, Tool
    from tests.rooms.test_room_native_connection_scope import _configuration
    from tests.rooms.test_room_run_jobs import _pin_room_text

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db)
    resource = Tool(name="Clock", is_system=True, definition_key="builtin:current_datetime")
    db.add(resource)
    await db.flush()
    db.add(AgentToolLink(agent_id=rows.agent.id, tool_id=resource.id))
    rows.agent.middleware_configs = [
        {"type": "human_in_the_loop", "params": {"interrupt_on": {"current_datetime": True}}}
    ]
    await _pin_room_text(db, rows, "off")
    rows.run.metadata_json = {**(rows.run.metadata_json or {}), "room_control_version": 5}
    await db.flush()
    cfg = await _configuration(db, rows)
    assert selected_clock_id(cfg.tools_config) == resource.id
    [selected] = cfg.tools_config
    clock = create_tool_for_runtime(selected)
    ordinary = create_tool_for_runtime({"definition_key": "builtin:current_datetime"})
    assert clock is not None and ordinary is not None
    assert is_room_clock_tool(clock) and not is_room_clock_tool(ordinary)
    assert cfg.conversation_gate is not None
    assert allowed_room_tools(cfg.conversation_gate, cfg.room_execution, [clock, ordinary]) == [
        clock
    ]
    for tool in (clock, ordinary):
        schema = tool.tool_call_schema
        assert isinstance(schema, type) and issubclass(schema, BaseModel)
        assert schema.model_json_schema()["properties"] == {}
