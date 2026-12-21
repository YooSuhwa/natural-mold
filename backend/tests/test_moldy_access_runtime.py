from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import StructuredTool
from sqlalchemy import select

from app.agent_runtime import moldy_access, moldy_platform
from app.agent_runtime.moldy_budget import MainHistory
from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.models.conversation_run import ConversationRunToolReceipt
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from tests.agent_runtime.test_moldy_budget import prompt
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_recovery_tool_receipts import builtin, request
from tests.test_moldy_access import accounts as accounts
from tests.test_moldy_access import apply, command, fresh
from tests.test_moldy_access import ready as ready
from tests.test_moldy_access_run import CTX
from tests.test_moldy_access_run import queue as queue
from tests.test_moldy_sessions import configured as configured

pytestmark = pytest.mark.usefixtures("concurrent_sqlite_sessions")


@pytest.fixture
async def claimed_main(db, ready, queue):
    await queue(ready)
    cid = UUID(ready["execution_conversation_id"])
    claimed = await claim_next_input(db, conversation_id=cid, context=CTX)
    assert claimed
    run = claimed.run
    await transition_run(db, run, "running", worker_instance_id="access-worker")
    fence = claim_run_owner(run, "access-worker")
    await db.commit()
    assert fence.main_access and fence.main_tool_owner
    with run_fence_scope(fence):
        yield claimed, fence


def synthetic(name):
    async def operation() -> str:
        return "unexpected"

    return StructuredTool.from_function(coroutine=operation, name=name, description="unsafe")


async def test_read_only_changes_provider_tools_without_mutating_the_checkpoint(
    client, claimed_main
):
    claimed, _ = claimed_main
    await apply(client, command(await fresh(client)))
    tools = [
        moldy_platform.tool(AsyncMock()),
        moldy_platform.visual_tool(AsyncMock()),
        builtin("current_datetime"),
        moldy_platform.proposal_tool(AsyncMock()),
        builtin("web_search"),
        synthetic("current_datetime"),
        synthetic("write_file"),
        synthetic("moldy_save_private_draft"),
        synthetic("save_user_memory"),
        {"name": "unknown"},
    ]
    message = HumanMessage(content="초안 한 문장", id=str(claimed.input.id))
    original = prompt([message]).override(
        tools=tools, system_message=SystemMessage(content="base"), tool_choice="required"
    )
    handler = AsyncMock()
    await MainHistory().awrap_model_call(original, handler)
    assert handler.await_args and original.system_message
    limited = handler.await_args.args[0]
    assert limited.tools == tools[:3]
    assert limited.tool_choice is None
    assert limited.system_message.text == "base\n\n" + moldy_access.READ_RULE
    assert limited.messages[-1].content == message.content
    assert original.tools == tools and original.system_message.text == "base"


@pytest.mark.parametrize(
    "name",
    [
        "moldy_platform_read",
        "web_search",
        "task",
        "execute_in_skill",
        "edit_file",
        "save_agent_memory",
        "moldy_save_private_draft",
        "unknown",
    ],
)
async def test_live_tool_guard_stops_dispatch_before_reservation(client, claimed_main, db, name):
    tool = builtin(name) if name == "web_search" else synthetic(name)
    call = request(tool)
    handler = AsyncMock()
    assert await moldy_access.denial(call) is None
    await apply(client, command(await fresh(client)))
    denial = await RecoveryToolMiddleware().awrap_tool_call(call, handler)
    assert isinstance(denial, ToolMessage) and denial.status == "error"
    assert "ACCESS_READ_ONLY" in denial.content
    handler.assert_not_awaited()
    assert await db.scalar(select(ConversationRunToolReceipt)) is None
    await apply(client, command(await fresh(client), "standard"))
    assert await moldy_access.denial(call)
    assert not await moldy_access.denial(request(builtin("current_datetime")))


async def test_steer_keeps_the_main_worker_binding_after_model_selection(claimed_main):
    from dataclasses import replace
    from uuid import uuid4

    from app.agent_runtime.runtime_config import OrganizationChatConfig
    from app.chat_recovery.fence import RunOwnershipLost, fence_for_run
    from app.services.conversation_run_steers import _require_worker_ownership

    claimed, _ = claimed_main
    run = claimed.run
    run.metadata_json = {**(run.metadata_json or {}), "moldy_return_sources": []}
    base = fence_for_run(run)
    cfg = OrganizationChatConfig(
        provider="openai_compatible",
        model_name="local-book-club",
        model_id=str(uuid4()),
        api_key=None,
        base_url=None,
        tools_config=[],
        system_prompt="",
        thread_id=str(base.conversation_id),
        org_context=CTX,
        main_output_limit=1024,
        archive_days=1,
    )
    current = base.with_config(cfg)
    assert current.main_model_id == cfg.model_id
    assert current.main_output_limit == (cfg.model_name, 1024)
    with run_fence_scope(current):
        _require_worker_ownership(run)
    for change in (
        {"worker_instance_id": "retired"},
        {"owner_token": uuid4()},
        {"generation": base.generation + 1},
        {"conversation_id": uuid4()},
        {"main_access": False},
        {"main_draft": "full"},
        {"return_sources": None},
    ):
        with run_fence_scope(replace(current, **change)), pytest.raises(RunOwnershipLost):
            _require_worker_ownership(run)


@pytest.mark.parametrize(
    ("content", "wording"),
    [
        ('{"code":"ACCESS_READ_ONLY","executed":false}', "저장하지 않았어요"),
        ('{"saved":false,"code":"ACCESS_CHANGED"}', "저장하지 않았어요"),
        ('{"saved":true}', "확인하지 못했어요"),
        ("indeterminate", "확인하지 못했어요"),
    ],
)
async def test_draft_failure_cannot_be_reported_as_success_by_the_model(
    claimed_main, content, wording
):
    from langchain_core.messages import AIMessage

    from app.approvals.moldy_access import DRAFT

    provider = AsyncMock(return_value=AIMessage(content="저장했어요."))
    call = AIMessage(
        content="", tool_calls=[{"name": DRAFT, "id": "write", "args": {"text": "원문"}}]
    )
    tool = ToolMessage(name=DRAFT, tool_call_id="write", content=content)
    request = prompt([HumanMessage(content="사본 저장"), call, tool])
    answer = await RecoveryToolMiddleware().awrap_model_call(request, provider)
    provider.assert_not_awaited()
    assert wording in answer.content
    assert "원문" not in answer.content
    assert not answer.tool_calls
    assert tool.content == content


async def test_draft_id_never_leaves_the_tool_receipt_and_followups_are_not_short_circuited(
    claimed_main,
):
    from uuid import uuid4

    from langchain_core.messages import AIMessage

    from app.approvals.moldy_access import DRAFT

    copy = str(uuid4())
    model = AsyncMock(return_value=AIMessage(content="Done"))
    call = AIMessage(
        content="", tool_calls=[{"name": DRAFT, "id": "write", "args": {"text": "Example"}}]
    )
    tool = ToolMessage(
        name=DRAFT, tool_call_id="write", content='{"saved":true,"draft_id":"' + copy + '"}'
    )
    request = prompt([HumanMessage(content="Save a copy"), call, tool])
    await RecoveryToolMiddleware().awrap_model_call(request, model)
    model.assert_awaited_once()
    assert model.await_args
    visible = model.await_args.args[0].messages
    assert visible[-1].content == '{"saved":true}'
    assert visible[-1].tool_call_id == "write"
    assert copy not in repr(visible)
    assert copy in tool.content
    failed = tool.model_copy(update={"content": '{"saved":false}', "status": "error"})
    later = request.override(
        messages=[
            *request.messages[:-1],
            failed,
            AIMessage(content="Not saved"),
            HumanMessage(content="Summarize"),
        ]
    )
    await RecoveryToolMiddleware().awrap_model_call(later, model)
    assert model.await_count == 2
    assert model.await_args
    assert model.await_args.args[0].messages[-1].content == "Summarize"
