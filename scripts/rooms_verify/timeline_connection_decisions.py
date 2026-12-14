"""Exercise requester-owned ConnectionGuard decisions on the two live Room APIs."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

from app.agent_runtime.checkpoint_messages import run_checkpoint
from app.agent_runtime.checkpointer import get_checkpointer
from app.services.ag_ui_pending_checkpoint import decode_pending_checkpoint
from room_http import checked
from timeline_answer import observe_protected_worker
from timeline_client import command, command_input, observe, post
from timeline_faults_approval import _pending_item
from timeline_faults_membership import _applied, _marker
from timeline_policy_reads import _page, _safe
from work_approval import APPROVE, _observe, _path, _rows, _visible, _wait

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import httpx
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


_WAIT = """
    SELECT w.id, w.request_id, w.task_id, w.assignment_id, w.conversation_id, w.run_id,
           w.interrupt_id, w.target_user_id, w.resumed_run_id, w.status,
           r.status AS physical, r.worker_instance_id, r.interrupt_id AS run_interrupt,
           a.status AS assignment, a.wait_reason, a.agent_id, l.observed_status
      FROM room_requests q
      JOIN room_assignments a ON a.request_id=q.id AND a.is_current
      JOIN room_question_waits w ON w.assignment_id=a.id AND w.kind='connection'
      JOIN room_assignment_runs l ON l.run_id=w.run_id AND l.assignment_id=a.id
      JOIN conversation_runs r ON r.id=l.run_id AND r.conversation_id=w.conversation_id
     WHERE q.message_id=:message AND q.room_id=:room
"""


@dataclass(frozen=True, slots=True)
class ConnectionWait:
    id: UUID
    run_id: UUID
    conversation_id: UUID
    interrupt_id: str = field(repr=False)
    assignment_id: UUID
    request_id: UUID
    task_id: UUID
    token: str = field(repr=False)
    attempt: int


def _peer(fx: WorkFixture, stack: TimelineStack, requester: httpx.AsyncClient) -> WorkFixture:
    origin = str(requester.base_url).rstrip("/")
    if origin not in stack.api_bases:
        raise AssertionError("The connection decision must use a real fixture replica")
    (other,) = (url for url in stack.api_bases if url != origin)
    return replace(fx, api_base=other)


def _wait_items(items: list[dict[str, Any]], assignment: UUID) -> list[dict[str, Any]]:
    return [
        {key: value for key, value in row.items() if value is not None}
        for row in items
        if row.get("assignmentId") == str(assignment) and row.get("kind") == "wait"
    ]


async def _private_card(
    client: httpx.AsyncClient,
    room: UUID,
    assignment: UUID,
    expected: dict[str, Any],
    private: tuple[str, ...],
) -> dict[str, Any]:
    page = await _page(client, room, assignment)
    rows = _wait_items(page["items"], assignment)
    if len(rows) != 1:
        raise AssertionError("The requester must see exactly one current connection wait")
    answer = rows[0].pop("answer", {})
    _own_connection(answer.pop("connection", None))
    _safe(page, private)
    if rows != [expected] or (
        set(answer) != {"kind", "answerToken", "attempt", "actions"}
        or answer["kind"] != "connection"
        or type(answer["attempt"]) is not int
        or answer["attempt"] != 1
        or answer["actions"] != ["retry", "skip", "cancel"]
        or not isinstance(answer["answerToken"], str)
        or len(bytes.fromhex(answer["answerToken"])) != 32
    ):
        raise AssertionError("Unexpected requester connection decision contract")
    return answer


def _own_connection(connection: object) -> None:
    """With the tool connection card on, the requester's own answer also names the news
    connection to fix (stage 5): their own, with no credential or account of anyone."""
    if connection is None:
        return
    if not isinstance(connection, dict) or (
        connection.get("version") != 1
        or connection.get("phase") != "in_run"
        or connection.get("fixable_by") != "me"
        or connection.get("reason") not in {"missing", "expired"}
        or connection.get("tool_names") != ["naver_search_news"]
        or not isinstance(resource := connection.get("resource"), dict)
        or (resource.get("type"), resource.get("name")) != ("tool", "naver_search_news")
        or not isinstance(connect := connection.get("connect"), dict)
        or connect.get("credential_id") is not None
        or {"subject_user_id", "left_out_by"} & set(connection)
    ):
        raise AssertionError("Unexpected requester connection requirement")


async def _check_replay(
    fx: WorkFixture,
    stack: TimelineStack,
    requester: httpx.AsyncClient,
    manager: httpx.AsyncClient,
    cursors: tuple[str, str],
    expected: dict[str, Any],
    private: tuple[str, ...],
) -> None:
    assignment = UUID(expected["assignmentId"])
    marker = _marker("연결 대기 공개 범위 확인")
    await post(requester, fx.room_id, marker)
    async with (
        observe(requester, fx.room_id, after=cursors[0]) as entitled,
        observe(manager, fx.room_id, after=cursors[1]) as public,
    ):
        await asyncio.gather(_applied(entitled, marker), _applied(public, marker))
        for stream, want in ((entitled, [expected]), (public, [])):
            items = [
                frame["value"]["item"]
                for frame in stream.received
                if frame.get("name") == "moldy.room.item"
            ]
            if _wait_items(items, assignment) != want:
                raise AssertionError("Unexpected connection wait in the Room stream")
        _safe(entitled.received, private)
        _safe(public.received, (expected["id"], *private))
        await stack.verify_transcripts([entitled.received, public.received])


async def await_connection_wait(
    fx: WorkFixture,
    stack: TimelineStack,
    requester: httpx.AsyncClient,
    message_id: UUID,
    assignment_id: UUID,
    *,
    cursors: tuple[str, str],
    private_markers: tuple[str, ...] = (),
) -> ConnectionWait:
    (row,) = await observe_protected_worker(
        fx,
        message_id,
        1,
        _observe(
            fx,
            _WAIT,
            message_id,
            "the requester's ConnectionGuard checkpoint",
            lambda rows: (
                len(rows) == 1
                and rows[0]["wait_reason"] == "connection"
                and rows[0]["observed_status"] == "interrupted"
            ),
        ),
    )
    if (
        (row["assignment_id"], row["target_user_id"], row["assignment"], row["physical"])
        != (assignment_id, fx.requester_id, "waiting", "interrupted")
        or row["run_interrupt"] != row["interrupt_id"]
        or row["resumed_run_id"] is not None
        or row["status"] != "pending"
        or not row["worker_instance_id"]
    ):
        raise AssertionError("The waiting assignment did not release its real worker run")
    saved = await run_checkpoint(
        row["conversation_id"], row["run_id"], saver=get_checkpointer(), tenant_id=fx.tenant_id
    )
    pending = decode_pending_checkpoint(saved) if saved else None
    if pending is None or pending.native_kinds != {row["interrupt_id"]: "auth_required"}:
        raise AssertionError("The worker did not record a single native connection interrupt")
    expected = await _pending_item(fx, assignment_id, row["id"], reason="connection")
    expected["canDecide"] = True
    hidden = (
        str(row["run_id"]),
        str(row["conversation_id"]),
        row["interrupt_id"],
        "naver_search_news",
        *private_markers,
    )
    other = _peer(fx, stack, requester)
    async with other.client("requester") as peer, other.client("manager") as manager:
        first, second = await asyncio.gather(
            _private_card(requester, fx.room_id, assignment_id, expected, hidden),
            _private_card(peer, fx.room_id, assignment_id, expected, hidden),
        )
        if first != second:
            raise AssertionError("The replicas projected different current connection decisions")
        token = first["answerToken"]
        private = (token, *hidden)
        for user in (requester, peer):
            summary = await _page(user, fx.room_id)
            if _wait_items(summary["items"], assignment_id) != [expected]:
                raise AssertionError("The room summary contains an unexpected private wait")
            _safe(summary, private)
        public = await _page(manager, fx.room_id)
        (card,) = (item for item in public["assignments"] if item["id"] == str(assignment_id))
        if (
            _wait_items(public["items"], assignment_id)
            or card["status"] != "waiting"
            or card.get("waitReason")
            or card["detailAllowed"] is not False
        ):
            raise AssertionError("The manager did not receive the coarse waiting assignment")
        _safe(public, (str(row["id"]), *private))
        await checked(
            manager, "GET", f"/api/rooms/{fx.room_id}/assignments/{assignment_id}/snapshot", 404
        )
        await _check_replay(fx, stack, requester, manager, cursors, expected, private)
    return ConnectionWait(
        row["id"],
        row["run_id"],
        row["conversation_id"],
        row["interrupt_id"],
        assignment_id,
        row["request_id"],
        row["task_id"],
        token,
        first["attempt"],
    )


async def decide_connection(
    fx: WorkFixture,
    stack: TimelineStack,
    requester: httpx.AsyncClient,
    wait: ConnectionWait,
    action: Literal["retry", "skip", "cancel"],
) -> dict[str, Any]:
    decision = command_input(
        fx.room_id,
        "room_answer",
        uuid4(),
        assignmentId=str(wait.assignment_id),
        waitId=str(wait.id),
        answerToken=wait.token,
        answer={"kind": "connection", "attempt": wait.attempt, "action": action},
    )
    other = _peer(fx, stack, requester)
    async with (
        other.client("manager") as manager,
        other.client("outsider") as outsider,
        other.client("requester") as peer,
    ):
        for unauthorized in (manager, outsider):
            await checked(
                unauthorized, "POST", f"/api/rooms/{fx.room_id}/commands", 404, json=decision
            )
        receipt, events = await command(requester, fx.room_id, decision)
        repeated, replay = await command(peer, fx.room_id, decision)
        if receipt != repeated or any(
            receipt.get(key) != str(value)
            for key, value in (
                ("waitId", wait.id),
                ("assignmentId", wait.assignment_id),
                ("requestId", wait.request_id),
                ("taskId", wait.task_id),
            )
        ):
            raise AssertionError("The replicated decision did not identify the original Room wait")
        _safe(
            [events, replay],
            (wait.token, wait.interrupt_id, str(wait.run_id), str(wait.conversation_id)),
        )
    return receipt


async def approve_retried_news(
    fx: WorkFixture,
    requester: httpx.AsyncClient,
    message_id: UUID,
    assignment_id: UUID,
    *,
    before_approval: Callable[[], Awaitable[None]] | None = None,
) -> UUID:
    """Approve the restored connection's independently authorized, still unexecuted news query."""
    from app.agent_runtime.checkpoint_messages import checkpoint_messages
    from app.agent_runtime.e2e_room_connection_script import ROOM_CONNECTION_QUERY
    from app.approvals.service import args_digest
    from langchain_core.messages import AIMessage

    (source,) = await _rows(fx, _WAIT, message_id)
    approval = await observe_protected_worker(
        fx, message_id, 2, _wait(fx, message_id, source["agent_id"])
    )
    (link,) = await _rows(
        fx,
        """
        SELECT w.status, w.run_id AS first, w.resumed_run_id, r.parent_run_id, p.args_digest,
               r.conversation_id, w.assignment_id, p.id AS approval_id,
               (SELECT count(*) FROM conversation_run_tool_receipts t
                 JOIN room_assignment_runs l ON l.run_id = t.run_id
                 WHERE l.assignment_id = w.assignment_id AND t.tool_name = 'naver_search_news'
                    AND t.status = 'completed') AS completions
          FROM room_requests q
          JOIN room_question_waits w ON w.request_id=q.id AND w.kind='connection'
          JOIN conversation_runs r ON r.id=w.resumed_run_id AND r.conversation_id=w.conversation_id
          JOIN approval_requests p ON p.room_assignment_id=w.assignment_id AND p.run_id=r.id
         WHERE q.message_id=:message AND q.room_id=:room
        """,
        message_id,
    )
    if (
        link["status"] != "resumed"
        or link["parent_run_id"] != link["first"]
        or link["resumed_run_id"] != approval["run_id"]
        or link["first"] == approval["run_id"]
        or link["conversation_id"] != approval["conversation_id"]
        or link["assignment_id"] != assignment_id
        or link["approval_id"] != approval["approval"]
        or link["completions"] != 0
    ):
        raise AssertionError("The pending tool approval does not belong to the retried connection")
    saver = get_checkpointer()
    saved = await run_checkpoint(
        approval["conversation_id"], approval["run_id"], saver=saver, tenant_id=fx.tenant_id
    )
    pending = decode_pending_checkpoint(saved) if saved else None
    if (
        saved is None
        or pending is None
        or pending.native_kinds != {approval["interrupt_id"]: "approval"}
    ):
        raise AssertionError("The retried worker did not reach a new native approval")
    (slot,) = pending.interrupts
    payload = slot["value"]
    actions = payload.get("action_requests", [])
    arguments = {"query": ROOM_CONNECTION_QUERY}
    history = await checkpoint_messages(saver, saved)
    model = next((message for message in reversed(history) if isinstance(message, AIMessage)), None)
    if (
        model is None
        or len(model.tool_calls) != 1
        or not model.tool_calls[0].get("id")
        or (model.tool_calls[0]["name"], model.tool_calls[0]["args"])
        != ("naver_search_news", arguments)
        or len(actions) != 1
        or actions[0].get("name") != "naver_search_news"
        or actions[0].get("args") != arguments
        or args_digest(payload) != link["args_digest"]
        or payload.get("review_configs")
        != [{"action_name": "naver_search_news", "allowed_decisions": ["approve", "reject"]}]
    ):
        raise AssertionError("The scoped approval must match the exact native model call")
    async with fx.client("manager") as manager, fx.client("outsider") as outsider:
        mine, member, outside = await asyncio.gather(
            _visible(requester), _visible(manager), _visible(outsider)
        )
        identifier = str(approval["approval"])
        if (
            identifier in member
            or identifier in outside
            or mine[identifier]["actions"]
            != [
                {
                    "name": "naver_search_news",
                    "args": None,
                    "description": None,
                    "allowed_decisions": ["approve", "reject"],
                }
            ]
        ):
            raise AssertionError("The tool approval must be private and omit its query")
        for user in (manager, outsider):
            await checked(user, "POST", _path(approval), 404, json=APPROVE)
    if before_approval is not None:
        await before_approval()
    await checked(requester, "POST", _path(approval), 200, json=APPROVE)
    return approval["run_id"]
