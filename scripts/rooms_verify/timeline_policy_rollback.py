"""Pause admission on one real API replica while its retained Room reads stay available."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from room_http import checked
from timeline_policy_commands import Command, accepted, require_status
from timeline_policy_reads import (
    _error,
    _hidden_target,
    _page,
    _path,
    _published_replay,
    _safe,
    consented_publication,
)
from timeline_policy_storage import durable_counts

if TYPE_CHECKING:
    import httpx
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


_STOP = "CONVERSATION_GATE_ROOM_TEXT_ENABLED"
_PAUSED = "CONVERSATION_GATE_ROLLOUT_PAUSED"


async def _capability(client: httpx.AsyncClient, room: UUID, *, enabled: bool) -> None:
    detail = (await checked(client, "GET", _path(room), 200)).json()
    if detail["id"] != str(room) or detail.get("textCommandsAvailable") is not enabled:
        raise AssertionError("The ordinary Room detail has the wrong text command capability")


@asynccontextmanager
async def _paused_replica(fx: WorkFixture, stack: TimelineStack) -> AsyncIterator[WorkFixture]:
    if fx.api_base != stack.api_bases[0] or stack.api_bases[1] == fx.api_base:
        raise ValueError("Expected distinct disposable API replicas")
    peer = replace(fx, api_base=stack.api_bases[1])
    env = stack.worker.env
    original = env.get(_STOP)
    if original != "true":
        raise ValueError("The isolated stack must start with Room text commands enabled")
    try:
        env[_STOP] = "false"
        try:
            await stack.restart_replica(1)
        finally:
            # Only this OS process has the paused env. Other future processes remain healthy.
            env[_STOP] = original
        async with fx.client() as primary, peer.client() as paused:
            await _capability(primary, fx.room_id, enabled=True)
            await _capability(paused, fx.room_id, enabled=False)
        yield peer
    finally:
        await stack.restart_replica(1)
        async with peer.client() as restored:
            await _capability(restored, fx.room_id, enabled=True)


async def capture_rollback_cursor(fx: WorkFixture, stack: TimelineStack) -> str:
    """Capture a real peer's paused-mode position before the requester consents to publication."""
    # Mention/request capabilities participate in the opaque cursor's recipient digest. A cursor
    # from the fully enabled replica intentionally cannot be substituted after an installation stop.
    async with _paused_replica(fx, stack) as peer, peer.client("manager") as member:
        return (await _page(member, fx.room_id, role="manager", replica=1))["cursor"]


async def _retained_reads(
    fx: WorkFixture,
    peer: WorkFixture,
    *,
    cursor: str,
    assignment: UUID,
    safe: str,
    forbidden: tuple[str, ...],
) -> int:
    room = fx.room_id
    async with peer.client("manager") as member, fx.client("manager") as primary:
        result = await consented_publication(fx, assignment)
        if safe not in result.body:
            raise AssertionError("Missing the complete worker result in the approved source")
        path = _path(room) + "/history"
        history = (await checked(member, "GET", path, 200, params={"around": result.id})).json()
        for page in (
            await _page(primary, room, role="manager", replica=0),
            await _page(member, room, role="manager", replica=1),
            history,
        ):
            _safe(page, forbidden)
            result.check_page(page)
        frames = await _published_replay(
            member, room, assignment, cursor, result=result, forbidden=forbidden
        )
    async with peer.client("outsider") as outsider:
        denied = (*forbidden, safe)
        await _hidden_target(outsider, _path(room), _path(uuid4()), cursor, denied)
        await _error(outsider, path + "?around=" + result.id, 404, forbidden=denied)
    return frames


async def _eligible_retry(fx: WorkFixture, assignment: UUID, message: UUID) -> Command:
    # Edit on the healthy replica to create the newer input revision required for explicit retry.
    async with fx.client() as client:
        page = await _page(client, fx.room_id)
        current = next(row for row in page["messages"] if row["id"] == str(message))
        edit = Command(
            fx.room_id,
            uuid4(),
            {
                "operation": "room_edit",
                "messageId": str(message),
                "expectedVersion": current["version"],
                "text": "설치 중지 중에 점검할 다음 입력 판본입니다.",
            },
        )
        updated = await accepted(edit, client)
        version = updated["messageVersion"]
        page = await _page(client, fx.room_id)
        matched = [
            a
            for a in page["assignments"]
            if a["id"] == str(assignment)
            and a["messageId"] == str(message)
            and a["canRetry"] is True
        ]
        if len(matched) != 1 or version != current["version"] + 1:
            raise AssertionError(
                "The healthy replica must offer a valid retry of this exact assignment"
            )
        return Command(
            fx.room_id,
            uuid4(),
            {
                "operation": "room_retry",
                "assignmentId": str(assignment),
                "messageId": str(message),
                "expectedVersion": version,
            },
        )


async def verify_installation_rollback(
    fx: WorkFixture,
    stack: TimelineStack,
    command: Command,
    receipt: dict,
    *,
    assignment_id: UUID,
    forbidden: tuple[str, ...],
    safe: str,
    before_publication: str,
) -> dict:
    if (
        not before_publication
        or command.room_id != fx.room_id
        or str(command.request_id) != receipt["clientRequestId"]
    ):
        raise ValueError("Need an accepted command and the pre-consent position for this Room")
    async with _paused_replica(fx, stack) as paused:
        frames = await _retained_reads(
            fx,
            paused,
            cursor=before_publication,
            assignment=assignment_id,
            safe=safe,
            forbidden=forbidden,
        )
        retry = await _eligible_retry(fx, assignment_id, UUID(receipt["messageId"]))
        async with paused.client() as requester:
            before = await durable_counts(fx)
            if await accepted(command, requester) != receipt or await durable_counts(fx) != before:
                raise AssertionError("Installation rollback changed an already committed command")
            for pending in (replace(command, request_id=uuid4()), retry):
                response = await pending.send(requester)
                require_status(response, 503, _PAUSED)
                _safe(response.json(), (*forbidden, safe))
                if await durable_counts(fx) != before:
                    raise AssertionError(
                        "A refused Room command created work, model calls or durable data"
                    )
    return {
        "paused_replica": 1,
        "uninterrupted_replica": 0,
        "existing_receipts_replayed": 1,
        "refused_new_targeted_posts": 1,
        "refused_eligible_retries": 1,
        "durable_changes_on_denials": 0,
        "retained_views": ["snapshot", "history", "replay"],
        "publication_replay_frames": frames,
        "outsider_denied_routes": 3,
        "text_capability_restored": True,
    }
