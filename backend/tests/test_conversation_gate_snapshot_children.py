"""Protected child history must keep each message, call and usage in its authorized lane."""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from ag_ui.core import ActivityMessage, AssistantMessage, ToolMessage, UserMessage

from app.agent_runtime.ag_ui_v1_activities import public_activity_message_id
from app.agent_runtime.ag_ui_v1_children import public_subagent_id
from app.agent_runtime.ag_ui_v1_issuance import public_tool_call_id, public_tool_result_id
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.snapshot import _HistoryProjection, protect_snapshot
from app.conversation_gate.snapshot_children import project_snapshot_children
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.tools.keys import DELEGATION_TOOL

pytestmark = pytest.mark.asyncio

THREAD = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
RUN = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
PUBLIC_RUN = "ordinary-chat"
ROOT_MESSAGE = "issuer"
CHILD = public_subagent_id(THREAD, ("first",))
NESTED = public_subagent_id(THREAD, ("first", "nested"))
CHILD_MESSAGE = str(uuid5(NAMESPACE_URL, "public child reply"))
NESTED_MESSAGE = str(uuid5(NAMESPACE_URL, "public nested reply"))
PARENT_CALL = public_tool_call_id(PUBLIC_RUN, None, ROOT_MESSAGE, "dispatch-first")
NESTED_CALL = public_tool_call_id(PUBLIC_RUN, CHILD, CHILD_MESSAGE, "dispatch-nested")
PRIVATE_TOOL = public_tool_call_id(PUBLIC_RUN, CHILD, CHILD_MESSAGE, "lookup")
GRANTS = frozenset({(RUN, CHILD), (RUN, NESTED)})
USAGE_ID = public_activity_message_id(PUBLIC_RUN, CHILD, "usage", CHILD_MESSAGE)


def _call(call_id: str, name: str) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": "private-args"},
    }


@pytest.fixture
def policy() -> GatePolicy:
    return GatePolicy(tenant_id=uuid4(), mode="enforce")


@pytest.fixture
def snapshot() -> AgUiSnapshot:
    run = {"runId": PUBLIC_RUN, "physicalRunId": RUN}
    first = {"parentMessageId": ROOT_MESSAGE, "parentToolCallId": PARENT_CALL}
    nested = {"parentMessageId": CHILD_MESSAGE, "parentToolCallId": NESTED_CALL}
    usage = {
        "run_id": PUBLIC_RUN,
        "assistant_msg_id": CHILD_MESSAGE,
        "public_message_id": CHILD_MESSAGE,
        "prompt_tokens": 12,
        "completion_tokens": 3,
        "ttft_ms": 17.5,
        "extra": "private-usage",
    }
    result_id = public_tool_result_id(PARENT_CALL)
    return AgUiSnapshot.model_validate(
        {
            "threadId": THREAD,
            "runId": PUBLIC_RUN,
            "runStatus": "completed",
            "selectedPhysicalRunId": RUN,
            "messages": [
                {
                    "id": ROOT_MESSAGE,
                    "role": "assistant",
                    "toolCalls": [_call(PARENT_CALL, DELEGATION_TOOL)],
                },
                {
                    "id": CHILD_MESSAGE,
                    "role": "assistant",
                    "subagentRunId": CHILD,
                    "content": "Summary from synthetic@example.org.",
                    "metadata": {"detail": "private-meta"},
                    "toolCalls": [
                        _call(NESTED_CALL, DELEGATION_TOOL),
                        _call(PRIVATE_TOOL, "private-name"),
                    ],
                },
                {
                    "id": NESTED_MESSAGE,
                    "role": "assistant",
                    "subagentRunId": NESTED,
                    "content": "Nested complete.",
                },
                {
                    "id": result_id,
                    "role": "tool",
                    "content": "private-result",
                    "toolCallId": PARENT_CALL,
                },
                {
                    "id": USAGE_ID,
                    "role": "activity",
                    "subagentRunId": CHILD,
                    "activityType": "moldy.usage",
                    "content": usage,
                },
            ],
            "messageLinks": [
                {**run, "messageId": ROOT_MESSAGE},
                {**run, **first, "messageId": CHILD_MESSAGE, "subagentRunId": CHILD},
                {**run, **nested, "messageId": NESTED_MESSAGE, "subagentRunId": NESTED},
                {**run, **first, "messageId": result_id},
                {
                    **run,
                    "messageId": USAGE_ID,
                    "parentMessageId": CHILD_MESSAGE,
                    "parentToolCallId": PARENT_CALL,
                    "subagentRunId": CHILD,
                },
            ],
            "subagents": [
                {
                    **run,
                    **first,
                    "subagentRunId": CHILD,
                    "name": "private-child",
                    "description": "private-instruction",
                    "status": "completed",
                    "result": "private-result",
                    "childTaskId": "private-control",
                    "todos": [{"id": "one", "content": "private-todo", "status": "pending"}],
                },
                {
                    **run,
                    **nested,
                    "subagentRunId": NESTED,
                    "parentSubagentRunId": CHILD,
                    "name": "private-nested",
                    "status": "completed",
                },
            ],
        }
    )


async def test_authorized_child_history_keeps_text_usage_and_call_structure(
    snapshot: AgUiSnapshot,
    policy: GatePolicy,
) -> None:
    projected = await project_snapshot_children(
        snapshot,
        policy,
        authorized_children=GRANTS,
        identifiers=_HistoryProjection(policy, {RUN, THREAD}).identifiers,
        unfinished_run_ids=(),
    )
    children = {row.subagent_run_id: row for row in projected.subagents}
    assert children[CHILD].name == children[NESTED].name == "subagent"
    assert children[CHILD].parent_tool_call_id == PARENT_CALL
    assert children[NESTED].parent_subagent_run_id == CHILD
    assert children[NESTED].parent_tool_call_id == NESTED_CALL
    assert projected.root_calls[ROOT_MESSAGE][0].function.name == DELEGATION_TOOL
    child = projected.messages[CHILD_MESSAGE]
    assert isinstance(child, AssistantMessage) and child.content
    assert child.content.startswith("Summary from ") and "synthetic" not in child.content
    assert child.subagent_run_id == CHILD
    assert child.tool_calls
    assert {c.id: c.function.name for c in child.tool_calls} == {
        NESTED_CALL: DELEGATION_TOOL,
        PRIVATE_TOOL: "tool",
    }
    assert {c.function.arguments for c in child.tool_calls} == {"{}"}
    nested = projected.messages[NESTED_MESSAGE]
    assert isinstance(nested, AssistantMessage) and nested.content == "Nested complete."
    assert projected.links[NESTED_MESSAGE].subagent_run_id == NESTED
    result = projected.messages[public_tool_result_id(PARENT_CALL)]
    assert isinstance(result, ToolMessage) and result.content == ""
    usage = projected.messages[USAGE_ID]
    assert isinstance(usage, ActivityMessage) and usage.subagent_run_id == CHILD
    assert usage.content == {
        "prompt_tokens": 12,
        "completion_tokens": 3,
        "ttft_ms": 17.5,
        "public_message_id": CHILD_MESSAGE,
        "assistant_msg_id": CHILD_MESSAGE,
        "run_id": PUBLIC_RUN,
    }
    values = [
        *projected.messages.values(),
        *projected.subagents,
        *projected.root_calls[ROOT_MESSAGE],
    ]
    assert all("private-" not in row.model_dump_json() for row in values)


async def test_unfinished_child_has_no_unsealed_text(
    snapshot: AgUiSnapshot,
    policy: GatePolicy,
) -> None:
    message = snapshot.messages[1]
    assert isinstance(message, AssistantMessage)
    message.content = "Incomplete sensitive-prefix@"
    projected = await project_snapshot_children(
        snapshot,
        policy,
        authorized_children=GRANTS,
        identifiers=_HistoryProjection(policy, {RUN, THREAD}).identifiers,
        unfinished_run_ids={RUN},
    )
    assert all(
        "sensitive-prefix" not in row.model_dump_json() for row in projected.messages.values()
    )


@pytest.mark.parametrize("case", ["write", "unbound", "old", "private", "unknown", "shared"])
async def test_protected_tool_results_only_restore_a_bound_public_write_notice(
    snapshot: AgUiSnapshot, case: str
) -> None:
    policy = GatePolicy(
        tenant_id=uuid4(), mode="enforce", surface=None if case == "shared" else "web_chat"
    )
    notice = "요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인해 주세요."
    source = snapshot.messages[0]
    result = snapshot.messages[3]
    assert isinstance(source, AssistantMessage) and source.tool_calls
    source.tool_calls[0].function.name = "submit_application"
    assert isinstance(result, ToolMessage)
    result.content = "private-result" if case == "private" else notice
    if case != "old":
        result.metadata = {
            "moldy": {
                "isError": True,
                "writeFailure": "unknown" if case == "unknown" else "timeout",
                "internal": "private-detail",
            }
        }
    if case == "unbound":
        snapshot.message_links[3].parent_message_id = "another"
    projected = await project_snapshot_children(
        snapshot,
        policy,
        identifiers=_HistoryProjection(policy, {RUN, THREAD}).identifiers,
        unfinished_run_ids=(),
    )
    if case == "unbound":
        assert result.id not in projected.messages
        return
    safe = projected.messages[result.id]
    assert isinstance(safe, ToolMessage)
    assert safe.content == (notice if case == "write" else "")
    assert safe.metadata == (
        {"moldy": {"isError": True, "writeFailure": "timeout"}} if case == "write" else None
    )
    assert "private-" not in safe.model_dump_json()


@pytest.mark.parametrize(
    "misbinding",
    [
        "missing-grant",
        "missing-child",
        "other-physical-run",
        "wrong-owner",
        "wrong-role",
        "cross-lane-usage",
    ],
)
async def test_cross_lane_or_unbound_content_is_withheld(
    snapshot: AgUiSnapshot,
    policy: GatePolicy,
    misbinding: str,
) -> None:
    if misbinding == "missing-child":
        snapshot.subagents.clear()
    elif misbinding == "other-physical-run":
        snapshot.message_links[1].physical_run_id = THREAD
    elif misbinding == "wrong-owner":
        snapshot.message_links[1].subagent_run_id = NESTED
    elif misbinding == "wrong-role":
        snapshot.messages[1] = UserMessage(
            id=CHILD_MESSAGE, subagent_run_id=CHILD, content="private-instruction"
        )
    elif misbinding == "cross-lane-usage":
        activity = snapshot.messages[-1]
        assert isinstance(activity, ActivityMessage)
        activity.content["assistant_msg_id"] = NESTED_MESSAGE
    projected = await project_snapshot_children(
        snapshot,
        policy,
        authorized_children=() if misbinding == "missing-grant" else GRANTS,
        identifiers=_HistoryProjection(policy, {RUN, THREAD}).identifiers,
        unfinished_run_ids=(),
    )
    if misbinding == "cross-lane-usage":
        assert USAGE_ID not in projected.messages
    else:
        assert CHILD_MESSAGE not in projected.messages


async def test_snapshot_restores_the_call_chain_without_exposing_child_instructions(
    snapshot: AgUiSnapshot,
    policy: GatePolicy,
) -> None:
    snapshot.active_tip_message_id = ROOT_MESSAGE
    protected = await protect_snapshot(snapshot, policy, authorized_children=GRANTS)
    assert protected.active_tip_message_id == ROOT_MESSAGE
    restored = {m.id: m for m in protected.messages}
    root = restored[ROOT_MESSAGE]
    assert isinstance(root, AssistantMessage) and root.tool_calls
    assert [call.id for call in root.tool_calls] == [PARENT_CALL]
    assert {s.subagent_run_id for s in protected.subagents} == {CHILD, NESTED}
    links = {link.message_id: link for link in protected.message_links}
    assert links[CHILD_MESSAGE].parent_message_id == ROOT_MESSAGE
    assert links[NESTED_MESSAGE].parent_message_id == CHILD_MESSAGE
    assert links[USAGE_ID].subagent_run_id == CHILD
    assert len(restored) == len(snapshot.messages)
    wire = protected.model_dump_json(by_alias=True)
    assert "private-" not in wire
    assert "synthetic" not in wire
